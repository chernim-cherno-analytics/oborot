from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
import sqlite3, os, tempfile, re as _re
from datetime import datetime
from typing import Optional

app = FastAPI()
# Аудит 17.08.2026: было allow_origins=["*"] — любой чужой сайт мог читать
# коммерческие данные и дёргать мутирующие ручки JS-ом посетителя.
app.add_middleware(CORSMiddleware, allow_origins=["https://oborot.onrender.com"],
                   allow_methods=["*"], allow_headers=["*"])

# Опциональный Basic Auth на весь сайт: включается, когда в env заданы
# SITE_USER и SITE_PASS (задаёт владелец в Render). Пока не заданы — ничего
# не меняется. Закрывает разом чтение коммерческих данных и порчу БД анонимами.
import secrets as _secrets
import base64 as _b64
from starlette.middleware.base import BaseHTTPMiddleware as _BAMw
from starlette.responses import Response as _BAResp

class _BasicAuthMiddleware(_BAMw):
    async def dispatch(self, request, call_next):
        user = os.environ.get("SITE_USER")
        pwd = os.environ.get("SITE_PASS")
        if user and pwd:
            hdr = request.headers.get("Authorization", "")
            ok = False
            if hdr.startswith("Basic "):
                try:
                    got = _b64.b64decode(hdr[6:]).decode("utf-8", "replace")
                    ok = _secrets.compare_digest(got, f"{user}:{pwd}")
                except Exception:
                    ok = False
            if not ok:
                return _BAResp(status_code=401, headers={"WWW-Authenticate": 'Basic realm="oborot"'})
        return await call_next(request)

app.add_middleware(_BasicAuthMiddleware)

# Витрина магазина (виджет «Наличие в магазинах») читает /api/stocks-bystore
# браузером посетителя. Аудит 17.08 закрыл CORS глобально и этим сломал виджет.
# Точечно возвращаем CORS только этому публичному эндпоинту и только доменам
# магазина — данные наличия и так показываются на страницах товаров.
_SHOP_WIDGET_ORIGINS = {
    "https://chernimcherno.com", "https://www.chernimcherno.com",
    "https://chernimcherno.store", "https://www.chernimcherno.store",
    "https://myshop-bso602.myinsales.ru",
}
class _ShopWidgetCORS(_BAMw):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path == "/api/stocks-bystore":
            _origin = request.headers.get("origin", "")
            if _origin in _SHOP_WIDGET_ORIGINS:
                response.headers["Access-Control-Allow-Origin"] = _origin
                response.headers["Vary"] = "Origin"
        return response
app.add_middleware(_ShopWidgetCORS)

# Prevent browsers from caching API responses (stale cache caused 1-byte JSON bugs)
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as _Req
class NoCacheAPIMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: _Req, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response
app.add_middleware(NoCacheAPIMiddleware)

# ─── Telegram ─────────────────────────────────────────────────────────────────
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT  = os.environ.get("TG_CHAT", "")

async def tg_send(text: str):
    import httpx
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(url, json={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"})
    except Exception as e:
        print(f"TG error: {e}")













DB_PATH = "/data/stocks.db"

def get_db():
    os.makedirs("/data", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL, sku_name TEXT NOT NULL,
        stock_qty REAL NOT NULL DEFAULT 0, uploaded_at TEXT NOT NULL,
        UNIQUE(date, sku_name))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_date ON stock_snapshots(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sku ON stock_snapshots(sku_name)")
    conn.execute("""CREATE TABLE IF NOT EXISTS hidden_items (
        sku_base TEXT PRIMARY KEY,
        hidden_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sales_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL, sku_name TEXT NOT NULL,
        qty REAL NOT NULL DEFAULT 0, revenue REAL NOT NULL DEFAULT 0,
        doc_type TEXT DEFAULT 'sale',
        UNIQUE(date, sku_name, doc_type))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_date ON sales_data(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_sku ON sales_data(sku_name)")
    conn.execute("""CREATE TABLE IF NOT EXISTS sku_costs (
        sku_base TEXT PRIMARY KEY,
        cost REAL NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sku_adjustments (
        project_id TEXT NOT NULL DEFAULT '',
        sku_base TEXT NOT NULL,
        qty_adj INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, sku_base))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS order_excluded (
        project_id TEXT NOT NULL DEFAULT '',
        sku_base TEXT NOT NULL,
        excluded_at TEXT NOT NULL,
        PRIMARY KEY (project_id, sku_base))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS order_added (
        project_id TEXT NOT NULL DEFAULT '',
        sku_base TEXT NOT NULL,
        added_at TEXT NOT NULL,
        PRIMARY KEY (project_id, sku_base))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        arrival_date TEXT NOT NULL,
        created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS transfers_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        report_date TEXT NOT NULL,
        saved_at TEXT NOT NULL,
        warehouses TEXT NOT NULL,
        data TEXT NOT NULL,
        UNIQUE(report_date))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS paris_shipments (id INTEGER PRIMARY KEY AUTOINCREMENT, shipment_date TEXT NOT NULL, saved_at TEXT NOT NULL, items TEXT NOT NULL, total_qty INTEGER NOT NULL DEFAULT 0, total_positions INTEGER NOT NULL DEFAULT 0)""")
    conn.commit(); conn.close()

init_db()

def _strip_size(n):
    return _re.sub(r'[\s]*\([^)]*\)[\s]*$', '', str(n)).strip()

# Алиасы: все ключи → каноническое имя товара
# Майки переименованы в футболки; Lost in summer → Love in summer
SKU_ALIASES = {
    'Черная майка без рукавов "No plans"': 'Черная футболка без рукавов "No plans"',
    'Голубая майка без рукавов "Call me maybe never"': 'Голубая футболка без рукавов "Call me maybe never"',
    'Белая майка без рукавов "Boysmint"': 'Белая футболка без рукавов "Boysmint"',
    'Черная футболка без рукавов "Love in summer"': 'Черная футболка без рукавов "Lost in summer"',
}

def _canon_name(n):
    """Strip size suffix and apply canonical name aliases (майка→футболка, Lost→Love)."""
    base = _strip_size(n)
    return SKU_ALIASES.get(base, base)

_analytics_cache = None
_analytics_cache_key = None

def get_analytics_cache_key(conn):
    row = conn.execute("SELECT COUNT(*) as c, MAX(date) as d FROM stock_snapshots").fetchone()
    return f"{row['c']}_{row['d']}"

ANALYTICS_JSON_PATH = "/data/analytics_cache.json"

def build_analytics_data(conn):
    dates = [r[0] for r in conn.execute("SELECT DISTINCT date FROM stock_snapshots ORDER BY date").fetchall()]
    if not dates:
        return {"dates": [], "stock": {}}
    rows = conn.execute("""
        SELECT date, sku_name, SUM(stock_qty) as qty
        FROM stock_snapshots
        GROUP BY date, sku_name
        ORDER BY date, sku_name
    """).fetchall()
    stock = {}
    for r in rows:
        base = _canon_name(r["sku_name"])
        if base not in stock:
            stock[base] = {}
        stock[base][r["date"]] = stock[base].get(r["date"], 0) + r["qty"]
    return {"dates": dates, "stock": stock}

# Окно оборачиваемости: последние 365 дней (решение Влада 28.12.2026, было 2 года).
# Год содержит все сезоны ровно по разу. Проверка на истории:
# claude/FORMULA_okno_i_trend_2026-12-28.md.
TURNOVER_WINDOW_DAYS = int(os.environ.get("TURNOVER_WINDOW_DAYS", "365"))
# Вещь, которой за год почти не было в наличии (меньше TURNOVER_MIN_DAYS дней),
# считается за 2 года с пометкой "old" («давно не было»).
TURNOVER_FALLBACK_DAYS = 730
TURNOVER_MIN_DAYS = 14

# Колонка «к прошлому году» (решение Влада 28.12.2026). В оборачиваемость не входит.
# Берём последние 90 дней и ТЕ ЖЕ календарные дни год назад, и только те пары,
# где вещь была в наличии в оба года. Иначе сравниваются разные периоды: у ремня
# «Заяц» 34 предновогодних дня сравнивались с октябрём и хвостом из 4 штук.
YOY_DAYS = 90
# Lamoda (ООО «КУПИШУЗ», комиссия): партия на их склад 14.07.2026 проведена
# отгрузкой, невыкупленное вернулось 28.11 возвратом на ОТК. Это перемещение, а не
# продажи, поэтому из сравнения с прошлым годом исключается. Поштучные заказы
# Lamoda (с ноября 2026) остаются продажами.
LAMODA_AGENT = "2f133822-52c8-11f1-0a80-0fd3003a388e"
LAMODA_ORDERS_SINCE = "2026-11-01"

def _consignment_moves(conn):
    """{база: {дата: [нетто-выручка, нетто-шт]}}: партии на комиссию и их возвраты."""
    from rebuild_history import TRADE_STORES
    names = list(TRADE_STORES.values())
    try:
        rows = conn.execute(
            "SELECT date, sku_name, doc_type, SUM(revenue) r, SUM(qty) q FROM sales_detail "
            "WHERE agent=? AND ((doc_type='sale' AND date<?) OR (doc_type='return' AND store NOT IN (%s))) "
            "GROUP BY date, sku_name, doc_type" % ",".join("?" * len(names)),
            [LAMODA_AGENT, LAMODA_ORDERS_SINCE] + names).fetchall()
    except sqlite3.OperationalError:   # таблицы ещё нет (первый запуск)
        return {}
    out = {}
    for r in rows:
        sign = 1 if r["doc_type"] == "sale" else -1
        cur = out.setdefault(_canon_name(r["sku_name"]), {}).setdefault(r["date"], [0.0, 0.0])
        cur[0] += sign * (r["r"] or 0); cur[1] += sign * (r["q"] or 0)
    return out

# Блокировка пересборки кэшей: rebuild вызывается из 5 мест (оба sync-эндпоинта,
# /api/upload, ручной rebuild, ночной синк APScheduler), которые могут работать
# параллельно. Без блокировки два потока писали в ОДИН .tmp-файл — записи
# перемешивались, os.replace публиковал битый JSON, и таблица «Остатки» падала
# у всех пользователей до следующей пересборки.
import threading as _threading
_rebuild_lock = _threading.Lock()

def rebuild_analytics_json(conn):
    """Build analytics + turnover caches (потокобезопасно, см. _rebuild_lock)."""
    with _rebuild_lock:
        return _rebuild_analytics_json_inner(conn)

def _rebuild_analytics_json_inner(conn):
    """Build analytics + turnover caches writing JSON to disk row-by-row (low memory)."""
    import json
    from datetime import date as _dt, timedelta

    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM stock_snapshots ORDER BY date").fetchall()]
    if not dates:
        empty = '{"dates":[],"stock":{}}'
        os.makedirs("/data", exist_ok=True)
        with open(ANALYTICS_JSON_PATH, "w") as f: f.write(empty)
        with open(TURNOVER_JSON_PATH, "w") as f: f.write('{"dates":[],"skus":{}}')
        return

    os.makedirs("/data", exist_ok=True)
    latest = dates[-1]

    def season(d):
        m = int(d[5:7])
        if m == 12 or m <= 2: return "winter"
        if m <= 5: return "spring"
        if m <= 8: return "summer"
        return "autumn"

    # Stream analytics JSON to disk and compute turnover in one pass
    atmp = ANALYTICS_JSON_PATH + ".tmp"
    ttmp = TURNOVER_JSON_PATH + ".tmp"
    skus_turnover = {}  # compact: {base: {dis,cs,sea_days}}
    dates_json = json.dumps(dates, ensure_ascii=False)

    # Продажи: одна выборка нетто по (SKU, дата) — из неё считаются окно,
    # сезоны и раскладка по интервалам сетки. Отдельных all-time сумм больше
    # нет: ВСЕ метрики оборачиваемости считаются в окне TURNOVER_WINDOW_DAYS
    # (ревизия 23.08 — раньше числитель брался за всю историю sales_data,
    # а знаменатель за всю историю снапшотов, и окна не совпадали).
    sales_rows = conn.execute(
        "SELECT sku_name, date, "
        "SUM(CASE WHEN doc_type='sale' THEN revenue ELSE -revenue END) as rev, "
        "SUM(CASE WHEN doc_type='sale' THEN qty ELSE -qty END) as q "
        "FROM sales_data GROUP BY sku_name, date"
    ).fetchall()
    sd_by_sku = {}   # sku_name -> {date: [нетто-выручка, нетто-шт]}
    for r in sales_rows:
        sd_by_sku.setdefault(r["sku_name"], {})[r["date"]] = [r["rev"] or 0.0, r["q"] or 0.0]
    sd_by_base = {}  # база (без размера, с алиасами) -> {date: [выручка, шт]}
    for sku_name, dmap in sd_by_sku.items():
        tgt = sd_by_base.setdefault(_canon_name(sku_name), {})
        for d, vq in dmap.items():
            cur = tgt.setdefault(d, [0.0, 0.0])
            cur[0] += vq[0]; cur[1] += vq[1]

    w_cutoff = (_dt.today() - timedelta(days=TURNOVER_WINDOW_DAYS - 1)).isoformat()
    f_cutoff = (_dt.today() - timedelta(days=TURNOVER_FALLBACK_DAYS - 1)).isoformat()
    consignment = _consignment_moves(conn)

    # Длина интервала каждой даты сетки (до следующей даты, потолок 7 дней).
    # Используется ТОЛЬКО для раскладки продаж по интервалам (_chart_bucket):
    # продажи «дыры» длиннее недели после даты сетки никуда не попадают.
    # В dis интервалы НЕ входят (ревизия 23.08): счёт вернулся к «одна дата
    # сетки в стоке = один день» — без календарных весов 18.08.
    from datetime import date as _date_cls
    _dw = []
    for _i, _d in enumerate(dates):
        if _i + 1 < len(dates):
            try:
                _g = (_date_cls.fromisoformat(dates[_i + 1]) - _date_cls.fromisoformat(_d)).days
            except Exception:
                _g = 1
            _dw.append(min(max(_g, 1), 7))
        else:
            _dw.append(1)

    # График оборачиваемости (фикс 21.08): выручку раскладываем по ИНТЕРВАЛАМ
    # сетки — продажи за [dates[i], dates[i] + weight_i) попадают в chart[i].
    # Раньше chart[i] = выручка ровно за дату снапшота: на недельной сетке
    # терялись продажи вт–вс (~6/7), а фронт делил на 7 дней за точку и на
    # дневной сетке занижал график ещё в 7 раз. Продажи в «дырах» длиннее
    # 7 дней и до первой даты сетки в график не попадают (как и в dis).
    import bisect as _bisect
    def _chart_bucket(sale_date):
        i = _bisect.bisect_right(dates, sale_date) - 1
        if i < 0:
            return None
        try:
            gap = (_date_cls.fromisoformat(sale_date) - _date_cls.fromisoformat(dates[i])).days
        except Exception:
            return None
        if i == len(dates) - 1:
            # Последняя точка весит 1 день: берём только продажи в сам день
            # снапшота, иначе продажи, пришедшие позже последнего снапшота
            # (синк остатков упал, а продажи загрузили), дают всплеск ÷1.
            return i if gap == 0 else None
        return i if gap < _dw[i] else None
    def _bucketize(chart_map):
        out = [0.0] * len(dates)
        for d, v in chart_map.items():
            i = _chart_bucket(d)
            if i is not None:
                out[i] += v
        return out

    # Пары дней «сегодняшний / год назад» для колонки «к прошлому году»
    _dset = set(dates)
    _yoy_pairs = []
    for _k in range(YOY_DAYS):
        _a = _date_cls.fromisoformat(latest) - timedelta(days=_k)
        _b = (_a - timedelta(days=365)).isoformat(); _a = _a.isoformat()
        if _a in _dset and _b in _dset:
            _yoy_pairs.append((_a, _b))

    def _yoy(stock_dm, sales_dmap, skip):
        """Последние 90 дней против тех же дней год назад, только дни, когда вещь
        была в наличии (остаток >= 3) в ОБА года. n: число пар дней; r1/r0: ₽ на
        день сейчас и год назад; q1/q0: штуки. Показывать или нет, решает страница."""
        lvl = {}; prev = 0
        for d in dates:
            prev = stock_dm.get(d, prev); lvl[d] = prev
        n = 0; r1 = r0 = q1 = q0 = 0.0
        for a, b in _yoy_pairs:
            if lvl[a] < 3 or lvl[b] < 3:
                continue
            n += 1
            va, vb = sales_dmap.get(a, (0, 0)), sales_dmap.get(b, (0, 0))
            sa, sb = skip.get(a, (0, 0)), skip.get(b, (0, 0))
            r1 += va[0] - sa[0]; q1 += va[1] - sa[1]
            r0 += vb[0] - sb[0]; q0 += vb[1] - sb[1]
        return {"n": n, "r1": round(r1 / n, 1) if n else 0, "r0": round(r0 / n, 1) if n else 0,
                "q1": round(q1, 1), "q0": round(q0, 1)}

    def _turnover_metrics(stock_dm, sales_dmap, w_cutoff=w_cutoff):
        """Метрики оборачиваемости одной строки (базы или размера).

        Формула (ревизия 23.08):
          * окно — последние TURNOVER_WINDOW_DAYS дней (год, решение 28.12);
          * «в стоке» = остаток строки >= 3 на дату сетки (порог по агрегату
            строки; для базы — сумма размеров и складов);
          * dis — ЧИСЛО ДАТ СЕТКИ в стоке, день за днём, без календарных
            весов (весовка 18.08 отменена);
          * nris/nqis — нетто-продажи ТОЛЬКО из интервалов дат «в стоке»
            того же окна. Оборачиваемость = nris/dis: числитель и
            знаменатель покрывают одни и те же дни;
          * nr/nq/ap — нетто-итоги за всё окно (справочно, колонка
            «выручка»); в оборачиваемости НЕ участвуют.
        prev тянется с самого начала истории, чтобы вход в окно начинался
        с последнего известного остатка, а не с нуля.
        """
        dis = 0; prev = 0
        sea_days = {"winter": 0, "spring": 0, "summer": 0, "autumn": 0}
        instock = set()
        for i, d in enumerate(dates):
            q = stock_dm.get(d, prev)  # нет строки на дату — переносим прошлое значение
            if q >= 3 and d >= w_cutoff:
                dis += 1; sea_days[season(d)] += 1; instock.add(i)
            prev = q
        nr = nq = nris = nqis = 0.0
        sea = {"winter": 0, "spring": 0, "summer": 0, "autumn": 0}
        for d, (v, q) in sales_dmap.items():
            if d >= w_cutoff:
                nr += v; nq += q
            i = _chart_bucket(d)
            if i is not None and i in instock:  # instock содержит только окно
                nris += v; nqis += q
                # Сезон (решение Влада 28.12): выручка тех же дней «в стоке»,
                # что и в знаменателе sea_days. Раньше сюда шла вся выручка сезона.
                sea[season(dates[i])] += v
        ap = nr / nq if nq > 0 else 0
        chart = _bucketize({d: vq[0] for d, vq in sales_dmap.items()})
        return {"dis": dis, "sea_days": sea_days, "nq": nq, "nr": nr, "ap": ap,
                "nris": nris, "nqis": nqis, "sea": sea, "chart": chart}

    # Get all SKU names first (to iterate base by base)
    sku_names = [r[0] for r in conn.execute(
        "SELECT DISTINCT sku_name FROM stock_snapshots ORDER BY sku_name").fetchall()]

    # First pass: collect all per-SKU data + build base aggregates
    sku_data = {}   # sku_name -> {date: qty}
    base_agg = {}   # base -> {date: qty}
    for sku_name in sku_names:
        rows = conn.execute(
            "SELECT date, SUM(stock_qty) as qty FROM stock_snapshots "
            "WHERE sku_name=? GROUP BY date", (sku_name,)).fetchall()
        dm = {r["date"]: r["qty"] for r in rows}
        sku_data[sku_name] = dm
        base = _canon_name(sku_name)
        if base not in base_agg:
            base_agg[base] = {}
        for d, q in dm.items():
            base_agg[base][d] = base_agg[base].get(d, 0) + q

    old_bases = set()
    with open(atmp, "w", encoding="utf-8") as af:
        af.write('{"dates":'); af.write(dates_json); af.write(',"stock":{')
        first = True
        # Write base-aggregate keys first (sum of all sizes)
        for base, dm in base_agg.items():
            if not first: af.write(",")
            first = False
            af.write(json.dumps(base, ensure_ascii=False))
            af.write(":")
            af.write(json.dumps(dm, ensure_ascii=False, separators=(",", ":")))
            # Оборачиваемость базы: окно год, счёт по датам сетки,
            # числитель выровнен со днями «в стоке» (см. _turnover_metrics)
            sales = sd_by_base.get(base, {})
            m = _turnover_metrics(dm, sales)
            m2 = _turnover_metrics(dm, sales, f_cutoff)
            dis2 = m2["dis"]
            if m["dis"] < TURNOVER_MIN_DAYS and dis2 > m["dis"]:
                m = m2; m["old"] = 1       # «давно не было»: считаем за 2 года
                old_bases.add(base)
            else:
                # Сезон, в котором за год вещь была в наличии меньше 14 дней,
                # берётся за 2 года (то же правило): иначе одна продажа или
                # возврат за пару дней давали тысячи или минус в колонке.
                two = [s for s in m["sea"] if m["sea_days"][s] < TURNOVER_MIN_DAYS
                       and m2["sea_days"][s] > m["sea_days"][s]]
                for s in two:
                    m["sea"][s] = m2["sea"][s]; m["sea_days"][s] = m2["sea_days"][s]
                if two:
                    m["sea2"] = two
            m["dis2"] = dis2               # дни в наличии за 2 года: отличить новинку
            m["yoy"] = _yoy(dm, sales, consignment.get(base, {}))
            m["cs"] = int(dm.get(latest, 0))
            skus_turnover[base] = m
        # Write per-size keys only where sku_name has a size suffix
        # Use canonical name (футболка instead of майка) for the output key
        written_sizes = {}  # canonical_sku -> aggregated dm (handles майка+футболка same size)
        for sku_name, dm in sku_data.items():
            base = _canon_name(sku_name)
            if _strip_size(sku_name) == sku_name:
                continue  # no size suffix — already included in base_agg (even if aliased)
            size_suffix = sku_name[len(_strip_size(sku_name)):]  # e.g. " (L)"
            canonical_sku = base + size_suffix  # e.g. "Черная футболка без рукавов ... (L)"
            if canonical_sku not in written_sizes:
                written_sizes[canonical_sku] = dict(dm)
            else:
                for d, q in dm.items():
                    written_sizes[canonical_sku][d] = written_sizes[canonical_sku].get(d, 0) + q

        for canonical_sku, dm in written_sizes.items():
            af.write(",")
            af.write(json.dumps(canonical_sku, ensure_ascii=False))
            af.write(":")
            af.write(json.dumps(dm, ensure_ascii=False, separators=(",", ":")))
            # Продажи размера: суммируем все исходные имена (алиасы),
            # мапящиеся в этот канонический размер
            sz_sales = {}
            for orig_sku in sku_data:
                if _canon_name(orig_sku) + orig_sku[len(_strip_size(orig_sku)):] == canonical_sku or orig_sku == canonical_sku:
                    for d, vq in sd_by_sku.get(orig_sku, {}).items():
                        cur = sz_sales.setdefault(d, [0.0, 0.0])
                        cur[0] += vq[0]; cur[1] += vq[1]
            # размер считается в том же окне, что и вся вещь
            m = _turnover_metrics(dm, sz_sales,
                                  f_cutoff if _canon_name(canonical_sku) in old_bases else w_cutoff)
            m["cs"] = int(dm.get(latest, 0))
            del m["sea_days"]  # размерным строкам сезонные дни не нужны (как и раньше)
            skus_turnover[canonical_sku] = m
        af.write("}}")
    os.replace(atmp, ANALYTICS_JSON_PATH)

    # Диагностика «потерянных продаж» (23.08): базы, у которых есть продажи в
    # окне, но НЕТ ни одной строки остатков — имя в документах МойСклада не
    # совпало с именем в отчёте остатков (пробелы, ё, кавычки, переименование).
    # Такая вещь на /turnover выглядит «без продаж» и падает в хвост, хотя
    # продаётся. Смотреть: /api/turnover-data → поле "orphans".
    orphans = {}
    for b, dmap in sd_by_base.items():
        if b in base_agg:
            continue
        onr = sum(vq[0] for d, vq in dmap.items() if d >= w_cutoff)
        onq = sum(vq[1] for d, vq in dmap.items() if d >= w_cutoff)
        if onr > 0 or onq > 0:
            orphans[b] = {"nr": round(onr, 2), "nq": round(onq, 1)}
    orphans = dict(sorted(orphans.items(), key=lambda kv: -kv[1]["nr"])[:100])

    # Write turnover cache. "dwv" — версия формулы/формата кэша:
    #   2 = dis в календарных днях (аудит 18.08, отменено),
    #   3 = chart по интервалам сетки (21.08),
    #   4 = ревизия 23.08: окно 2 года, dis по датам сетки (день за днём),
    #       числитель turn выровнен со днями «в стоке» (nris/nqis), orphans,
    #   5 = 28.12: сезоны считаются по выручке дней «в стоке», как и turn,
    #   6, 7 = 28.12: окно 365 дней, old/dis2 («давно не было»), yoy («к прошлому году»),
    #       sea2: сезоны, взятые за 2 года.
    # Валидация /api/turnover-data выбрасывает кэши со старой меткой, чтобы
    # после деплоя не отдавался старый файл.
    with open(ttmp, "w", encoding="utf-8") as tf:
        tf.write('{"dwv":7,"window_days":%d,"dates":' % TURNOVER_WINDOW_DAYS)
        tf.write(dates_json)
        tf.write(',"orphans":'); tf.write(json.dumps(orphans, ensure_ascii=False, separators=(",", ":")))
        tf.write(',"skus":'); tf.write(json.dumps(skus_turnover, ensure_ascii=False, separators=(",", ":")))
        tf.write("}")
    os.replace(ttmp, TURNOVER_JSON_PATH)
    print(f"Caches rebuilt: {len(dates)} dates, {len(sku_names)} SKUs")

_CP1252_MAP = {
    0x20AC:0x80,0x201A:0x82,0x0192:0x83,0x201E:0x84,0x2026:0x85,
    0x2020:0x86,0x2021:0x87,0x02C6:0x88,0x2030:0x89,0x0160:0x8A,
    0x2039:0x8B,0x0152:0x8C,0x017D:0x8E,0x2018:0x91,0x2019:0x92,
    0x201C:0x93,0x201D:0x94,0x2022:0x95,0x2013:0x96,0x2014:0x97,
    0x02DC:0x98,0x2122:0x99,0x0161:0x9A,0x203A:0x9B,0x0153:0x9C,
    0x017E:0x9E,0x0178:0x9F,
}

def _fix_xlrd_str(s):
    """Fix mojibake: if xlrd returned UTF-8 bytes mis-decoded as cp1252/latin-1,
    convert back to proper Unicode. Returns original string if not mojibake."""
    if not s:
        return s
    # If all chars are pure ASCII or already Cyrillic (U+0400+) — no fix needed
    if all(ord(c) < 0x80 or ord(c) >= 0x400 for c in s):
        return s
    try:
        b = bytearray()
        for c in s:
            n = ord(c)
            if n in _CP1252_MAP:
                b.append(_CP1252_MAP[n])
            elif n < 256:
                b.append(n)
            else:
                return s  # genuine Unicode char — not mojibake
        result = b.decode('utf-8')
        return result
    except (UnicodeDecodeError, ValueError):
        return s

def _try_parse_date_str(val, rxls):
    """Try to parse a date from a string. Returns YYYY-MM-DD or None."""
    # DD.MM.YYYY  e.g. 21.05.2026  ← МойСклад default, check first
    m = rxls.search(r'(\d{1,2})\.(\d{1,2})\.(\d{4})', val)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31 and y >= 2000:
            return "{}-{:02d}-{:02d}".format(y, mo, d)
    # MM/DD/YYYY  e.g. 05/21/2026
    m = rxls.search(r'(\d{1,2})/(\d{1,2})/(\d{4})', val)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y >= 2000:
            if a > 12:
                return "{}-{:02d}-{:02d}".format(y, b, a)
            else:
                return "{}-{:02d}-{:02d}".format(y, a, b)
    # YYYY-MM-DD
    m = rxls.search(r'(\d{4})-(\d{2})-(\d{2})', val)
    if m and int(m.group(1)) >= 2000:
        return m.group(0)
    return None

def _xlrd_serial_to_date(value, datemode, rxls):
    """Convert xlrd float to YYYY-MM-DD if it looks like a valid date serial."""
    import xlrd as _xl
    try:
        t = _xl.xldate_as_tuple(value, datemode)
        if 2015 <= t[0] <= 2035:
            return "{:04d}-{:02d}-{:02d}".format(*t[:3])
    except Exception:
        pass
    return None

def parse_xls(file_path, strict_date: bool = True):
    """strict_date=True — нераспознанная дата отчёта = ошибка (путь /api/upload,
    где дата становится датой снапшота). /api/parse-stock даты не пишет —
    зовёт с strict_date=False и получает report_date=None."""
    import xlrd, re as _rxls
    book = xlrd.open_workbook(file_path, encoding_override='utf-8')
    sheet = book.sheet_by_index(0)
    header_row = None
    name_col = None
    stock_col = None

    # ── Two-pass date detection: prioritize 'на момент' (actual stock date)
    # over 'отчет создан' (export timestamp)
    date_na_moment = None    # highest priority — actual snapshot date
    date_otchet = None       # fallback — export date
    date_serial = None       # last resort — bare Excel serial

    for i in range(min(25, sheet.nrows)):
        row_vals = [sheet.cell(i, j) for j in range(sheet.ncols)]

        # ── Find header row ──────────────────────────────────────────────────
        if header_row is None:
            row_strs = [str(c.value).strip() for c in row_vals]
            if any('аименование' in v for v in row_strs):
                header_row = i
                for j, v in enumerate(row_strs):
                    if 'аименование' in v: name_col = j
                    if 'статок' in v and 'умм' not in v.lower(): stock_col = j

        # ── Scan for date labels ─────────────────────────────────────────────
        for j, cell in enumerate(row_vals):
            if cell.ctype not in (1, 2, 3):
                continue
            val = str(cell.value).strip()

            # Label cell: check what label it is
            val_lower = val.lower()
            is_na_moment = 'на момент' in val_lower
            is_otchet = 'отчет создан' in val_lower or 'отчёт создан' in val_lower
            is_date_label = is_na_moment or is_otchet or 'дата' in val_lower

            if is_date_label:
                # Gather candidates from same cell + next 1-2 cells
                candidates = [val]
                for delta in (1, 2):
                    if j + delta < sheet.ncols:
                        nc = sheet.cell(i, j + delta)
                        candidates.append(str(nc.value).strip())
                        if nc.ctype == 3:
                            d = _xlrd_serial_to_date(nc.value, book.datemode, _rxls)
                            if d: candidates.append(d)
                for cand in candidates:
                    d = _try_parse_date_str(cand, _rxls)
                    if d:
                        if is_na_moment and date_na_moment is None:
                            date_na_moment = d
                        elif not is_na_moment and date_otchet is None:
                            date_otchet = d
                        break

            # Bare Excel date cell (no label nearby)
            elif cell.ctype == 3 and date_serial is None:
                d = _xlrd_serial_to_date(cell.value, book.datemode, _rxls)
                if d: date_serial = d

            # Bare float that looks like a date serial
            elif cell.ctype == 2 and date_serial is None:
                if 42005 <= cell.value <= 47848:
                    d = _xlrd_serial_to_date(cell.value, book.datemode, _rxls)
                    if d: date_serial = d

    # Pick best date: на момент > отчет создан > serial.
    # Фолбэк «сегодня» убран (аудит 18.08): старый отчёт с нераспознанной
    # датой ложился поверх сегодняшнего снапшота и портил текущие остатки.
    report_date = date_na_moment or date_otchet or date_serial
    if report_date is None and strict_date:
        raise ValueError("Не удалось распознать дату отчёта в файле — "
                         "загрузка отклонена (раньше такой файл молча ложился "
                         "на сегодняшнюю дату)")

    if header_row is None or name_col is None or stock_col is None:
        raise ValueError("Не найдена таблица с остатками (нет колонки Наименование/Остаток)")

    rows = []
    for i in range(header_row + 1, sheet.nrows):
        name = _fix_xlrd_str(str(sheet.cell_value(i, name_col)).strip())
        if not name or name in ('nan', 'Наименование', 'None'): continue
        try:
            qty = float(sheet.cell_value(i, stock_col))
        except Exception:
            qty = 0.0
        if qty <= 0: continue  # skip zero/negative stock rows
        rows.append({'sku_name': name, 'stock_qty': qty})
    if not rows:
        raise ValueError("Таблица пустая")
    return report_date, rows

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 МБ — с запасом больше любой выгрузки МС

async def _read_upload_limited(file):
    """Читает файл загрузки с лимитом размера (аудит 18.08: лимита не было —
    гигантский файл валил инстанс по памяти)."""
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"Файл больше {MAX_UPLOAD_BYTES // (1024*1024)} МБ — "
                                 "это не похоже на выгрузку МойСклада")
    return data

@app.post("/api/upload")
async def upload_stock(file: UploadFile = File(...), force: int = 0):
    if not file.filename.lower().endswith('.xls'):
        raise HTTPException(400, "Только файлы .xls из МоегоСклада")
    _data = await _read_upload_limited(file)
    with tempfile.NamedTemporaryFile(suffix='.xls', delete=False) as tmp:
        tmp.write(_data); tmp_path = tmp.name
    try:
        date_str, rows = parse_xls(tmp_path)
    except Exception as e:
        os.unlink(tmp_path); raise HTTPException(400, str(e))
    finally:
        if os.path.exists(tmp_path): os.unlink(tmp_path)
    conn = get_db()
    # Защита от частичной выгрузки (аудит 18.08): клиентские страницы считают
    # «нет строки на последнюю дату = остаток 0». Файл с частью SKU (например,
    # выгрузка одного склада), датированный позже последнего синка, мгновенно
    # «обнулял» весь остальной сток на всех страницах до следующего синка.
    if not force:
        last = conn.execute("SELECT MAX(date) FROM stock_snapshots").fetchone()[0]
        if last and date_str >= last:
            prev_cnt = conn.execute(
                "SELECT COUNT(*) FROM stock_snapshots WHERE date=? AND stock_qty>0",
                (last,)).fetchone()[0]
            if prev_cnt and len(rows) < 0.7 * prev_cnt:
                conn.close()
                raise HTTPException(400,
                    f"Файл покрывает {len(rows)} SKU при {prev_cnt} в последнем "
                    f"снапшоте ({last}) — похоже на ЧАСТИЧНУЮ выгрузку (один склад/фильтр). "
                    f"Такая загрузка обнулила бы остальной сток на всех страницах. "
                    f"Если это осознанно — повторите с ?force=1")
    uploaded_at = datetime.now().isoformat()
    inserted = 0
    updated = 0
    # Log first SKU to diagnose encoding on server
    if rows:
        import logging
        logging.warning(f"UPLOAD first SKU repr: {repr(rows[0]['sku_name'])}")
        logging.warning(f"UPLOAD has nowhere: {any('owhere' in r['sku_name'] for r in rows)}")
    for row in rows:
        conn.execute(
            "INSERT OR REPLACE INTO stock_snapshots (date,sku_name,stock_qty,uploaded_at) VALUES (?,?,?,?)",
            (date_str, row['sku_name'], row['stock_qty'], uploaded_at))
        inserted += 1
    conn.commit(); conn.close()
    global _analytics_cache, _analytics_cache_key
    _analytics_cache = None
    _analytics_cache_key = None
    conn2 = get_db()
    rebuild_analytics_json(conn2)
    conn2.close()
    return {"date": date_str, "inserted": inserted, "total_skus": len(rows),
            "_debug_sample": [r['sku_name'] for r in rows if 'owhere' in r['sku_name'].lower()][:3]}


@app.post("/api/debug-parse-xls")
async def debug_parse_xls(file: UploadFile = File(...)):
    """Debug: show exactly what xlrd returns for SKU names, with repr()."""
    import xlrd
    with tempfile.NamedTemporaryFile(suffix='.xls', delete=False) as tmp:
        tmp.write(await _read_upload_limited(file)); tmp_path = tmp.name
    try:
        results = {}
        for enc in [None, 'utf-8', 'cp1251', 'latin-1']:
            try:
                kw = {'encoding_override': enc} if enc else {}
                book = xlrd.open_workbook(tmp_path, **kw)
                sheet = book.sheet_by_index(0)
                names = []
                for i in range(min(sheet.nrows, 500)):
                    v = sheet.cell_value(i, 3)
                    if v and 'owhere' in str(v).lower():
                        names.append({'row': i, 'repr': repr(str(v)), 'value': str(v)})
                results[str(enc)] = {'found': len(names), 'samples': names[:3]}
            except Exception as e:
                results[str(enc)] = {'error': str(e)}
        return results
    finally:
        if os.path.exists(tmp_path): os.unlink(tmp_path)

@app.delete("/api/debug-delete-sku")
def debug_delete_sku(q: str, request: _Req = None):
    _check_db_key(request)  # аудит 17.08.2026: удаление снапшотов было открыто по URL
    """Delete all stock_snapshots rows where sku_name contains q (for fixing corrupted data)."""
    conn = get_db()
    count = conn.execute(
        "SELECT COUNT(*) as c FROM stock_snapshots WHERE LOWER(sku_name) LIKE ?",
        (f"%{q.lower()}%",)
    ).fetchone()["c"]
    conn.execute("DELETE FROM stock_snapshots WHERE LOWER(sku_name) LIKE ?", (f"%{q.lower()}%",))
    conn.commit(); conn.close()
    global _analytics_cache, _analytics_cache_key
    _analytics_cache = None; _analytics_cache_key = None
    import os
    if os.path.exists(ANALYTICS_JSON_PATH): os.remove(ANALYTICS_JSON_PATH)
    if os.path.exists(TURNOVER_JSON_PATH): os.remove(TURNOVER_JSON_PATH)
    return {"deleted": count, "query": q}

@app.get("/api/debug-stock-totals")
def debug_stock_totals():
    """Show total stock per date to find dates with inflated numbers."""
    conn = get_db()
    rows = conn.execute(
        "SELECT date, COUNT(DISTINCT sku_name) as sku_count, SUM(stock_qty) as total_qty "
        "FROM stock_snapshots GROUP BY date ORDER BY date DESC LIMIT 30"
    ).fetchall()
    conn.close()
    return [{"date": r["date"], "sku_count": r["sku_count"], "total_qty": r["total_qty"]} for r in rows]

@app.get("/api/debug-sku-search")
def debug_sku_search(q: str = "nowhere"):
    """Search for SKU names in DB containing the query string (case-insensitive)."""
    conn = get_db()
    rows = conn.execute(
        "SELECT DISTINCT sku_name, COUNT(*) as dates, SUM(stock_qty) as total_qty "
        "FROM stock_snapshots WHERE LOWER(sku_name) LIKE ? "
        "GROUP BY sku_name ORDER BY sku_name",
        (f"%{q.lower()}%",)
    ).fetchall()
    conn.close()
    results = [{"sku_name": r["sku_name"], "repr": repr(r["sku_name"]),
                "dates": r["dates"], "total_qty": r["total_qty"],
                "stripped": _re.sub(r'[\s]*\([^)]*\)[\s]*$', '', str(r["sku_name"])).strip()}
               for r in rows]
    return {"count": len(results), "results": results}

@app.get("/api/debug-skus")
def debug_skus():
    """Show sample sku_names to understand naming format."""
    conn = get_db()
    rows = conn.execute(
        "SELECT DISTINCT sku_name FROM stock_snapshots ORDER BY sku_name LIMIT 200"
    ).fetchall()
    conn.close()
    names = [r["sku_name"] for r in rows]
    has_parens = [n for n in names if "(" in n]
    has_slash   = [n for n in names if "/" in n]
    return {
        "total": len(names),
        "sample": names[:40],
        "has_parens": has_parens[:30],
        "has_slash": has_slash[:20],
    }

@app.get("/api/dates")
def get_dates():
    conn = get_db()
    rows = conn.execute("SELECT date, COUNT(DISTINCT sku_name) as sku_count FROM stock_snapshots GROUP BY date ORDER BY date DESC").fetchall()
    conn.close()
    return [{"date": r["date"], "sku_count": r["sku_count"]} for r in rows]

@app.get("/api/stocks")
def get_stocks(date: Optional[str]=None, search: Optional[str]=None, page: int=1, per_page: int=50):
    conn = get_db()
    if not date:
        row = conn.execute("SELECT MAX(date) as d FROM stock_snapshots").fetchone()
        date = row["d"]
    if not date:
        return {"date": None, "items": [], "total": 0, "pages": 0}
    cond = ["date = ?"]; params = [date]
    if search:
        cond.append("LOWER(sku_name) LIKE ?"); params.append(f"%{search.lower()}%")
    where = " AND ".join(cond)
    total = conn.execute(f"SELECT COUNT(*) as c FROM stock_snapshots WHERE {where}", params).fetchone()["c"]
    rows = conn.execute(f"SELECT sku_name, stock_qty FROM stock_snapshots WHERE {where} ORDER BY sku_name LIMIT ? OFFSET ?",
                        params+[per_page,(page-1)*per_page]).fetchall()
    conn.close()
    return {"date": date, "items": [{"sku_name": r["sku_name"], "stock_qty": r["stock_qty"]} for r in rows],
            "total": total, "pages": -(-total//per_page)}

@app.get("/api/stocks/all")
def get_all_stocks():
    """Serve pre-built analytics cache from disk. Zero memory usage."""
    if os.path.exists(ANALYTICS_JSON_PATH) and os.path.getsize(ANALYTICS_JSON_PATH) > 100:
        return FileResponse(ANALYTICS_JSON_PATH, media_type="application/json")
    # Cache missing — build it
    conn = get_db()
    rebuild_analytics_json(conn)
    conn.close()
    if os.path.exists(ANALYTICS_JSON_PATH):
        return FileResponse(ANALYTICS_JSON_PATH, media_type="application/json")
    return {"dates": [], "stock": {}}

@app.get("/api/stats")
def get_stats():
    conn = get_db()
    r1 = conn.execute("SELECT COUNT(*) as c FROM stock_snapshots").fetchone()["c"]
    r2 = conn.execute("SELECT COUNT(DISTINCT sku_name) as c FROM stock_snapshots").fetchone()["c"]
    r3 = conn.execute("SELECT COUNT(DISTINCT date) as c FROM stock_snapshots").fetchone()["c"]
    dr = conn.execute("SELECT MIN(date) as mn, MAX(date) as mx FROM stock_snapshots").fetchone()
    conn.close()
    return {"total_records": r1, "total_skus": r2, "total_dates": r3, "date_from": dr["mn"], "date_to": dr["mx"]}

@app.post("/api/hide")
async def hide_item(data: dict):
    conn = get_db()
    conn.execute("INSERT OR IGNORE INTO hidden_items (sku_base, hidden_at) VALUES (?,?)",
                 (data["sku_base"], datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"ok": True}

@app.delete("/api/hide/{sku_base}")
def unhide_item(sku_base: str):
    conn = get_db()
    conn.execute("DELETE FROM hidden_items WHERE sku_base=?", (sku_base,))
    conn.commit(); conn.close()
    return {"ok": True}

@app.get("/api/hidden")
def get_hidden():
    conn = get_db()
    rows = conn.execute("SELECT sku_base FROM hidden_items ORDER BY hidden_at DESC").fetchall()
    conn.close()
    return [r["sku_base"] for r in rows]

@app.post("/api/upload-sales")
async def upload_sales(file: UploadFile = File(...)):
    import csv, io
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(400, "Только CSV файлы")
    content_bytes = await _read_upload_limited(file)
    try:
        text = content_bytes.decode("utf-8-sig")
    except:
        text = content_bytes.decode("cp1251")

    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)

    if not rows:
        raise HTTPException(400, "Файл пустой")

    import pandas as pd
    df = pd.DataFrame(rows)

    if "Артикул" in df.columns:
        df = df[df["Артикул"].notna() & (df["Артикул"].astype(str).str.strip() != "")]

    # Тип документа определяем ПО КАЖДОЙ строке из колонки «Документ»
    # (аудит 18.08): раньше решала эвристика по имени файла и первой строке —
    # переименованный файл возвратов записывал возвраты как продажи (выручка
    # завышалась дважды), смешанные выгрузки портились целиком. Фолбэк на имя
    # файла — только если колонки «Документ» нет.
    fallback_is_return = "возврат" in file.filename.lower()
    if "Документ" in df.columns:
        df["_dtype"] = df["Документ"].astype(str).str.lower().map(
            lambda s: "return" if "возврат" in s else "sale")
        # Ревью 18.08: имя файла говорит «возвраты», а в колонке «Документ»
        # ни одной возвратной строки (пустые ячейки/нестандартные названия) —
        # раньше весь файл молча записался бы как ПРОДАЖИ, инвертировав знак.
        if fallback_is_return and (df["_dtype"] == "return").sum() == 0:
            raise HTTPException(400,
                "Файл называется «возвраты», но в колонке «Документ» не найдено "
                "ни одной строки со словом «возврат» — загрузка отклонена, "
                "проверь выгрузку (иначе возвраты записались бы как продажи)")
    else:
        df["_dtype"] = "return" if fallback_is_return else "sale"

    df["Дата"] = pd.to_datetime(df["Дата документа"], dayfirst=True).dt.date
    for col in ["Количество", "Сумма"]:
        df[col] = (df[col].astype(str)
                   .str.replace("\xa0", "", regex=False)
                   .str.replace(" ", "", regex=False)
                   .str.replace(",", ".", regex=False))
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    conn = get_db()
    from collections import defaultdict
    agg = defaultdict(lambda: {"qty": 0.0, "revenue": 0.0})
    for _, row in df.iterrows():
        key = (str(row["Дата"]), str(row["Наименование"]).strip(), row["_dtype"])
        agg[key]["qty"]     += float(row["Количество"])
        agg[key]["revenue"] += float(row["Сумма"])
    # Удаляем только пары (тип, даты этого типа в файле) и СЧИТАЕМ удалённое:
    # раньше DELETE был тихим — частичная выгрузка (один магазин) молча
    # усекала историю всех каналов за задетые даты. Теперь масштаб замены
    # виден в ответе (deleted_*), а даты чужого типа не трогаются.
    deleted = {}
    for dtype in ("sale", "return"):
        dts = sorted({k[0] for k in agg if k[2] == dtype})
        if not dts:
            continue
        placeholders = ",".join("?" * len(dts))
        cur = conn.execute(
            f"DELETE FROM sales_data WHERE doc_type=? AND date IN ({placeholders})",
            [dtype] + dts)
        deleted[dtype] = {"rows": cur.rowcount, "dates": dts}
    inserted = 0
    for (date, sku_name, dtype), vals in agg.items():
        try:
            conn.execute(
                "INSERT OR REPLACE INTO sales_data (date, sku_name, qty, revenue, doc_type) VALUES (?,?,?,?,?)",
                (date, sku_name, vals["qty"], vals["revenue"], dtype)
            )
            inserted += 1
        except: pass
    conn.commit()
    date_from = str(df["Дата"].min())
    date_to = str(df["Дата"].max())
    conn.close()
    # Инвалидируем кэши: раньше загруженные продажи не попадали в
    # /api/turnover-data (и в Заказ/Бюджет) до ночного синка — следующий
    # запрос теперь пересоберёт кэш из свежих данных.
    global _analytics_cache, _analytics_cache_key
    _analytics_cache = None; _analytics_cache_key = None
    for _p in (ANALYTICS_JSON_PATH, TURNOVER_JSON_PATH):
        try:
            if os.path.exists(_p): os.remove(_p)
        except OSError: pass
    return {"inserted": inserted, "deleted": deleted,
            "types": sorted({k[2] for k in agg}),
            "date_from": date_from, "date_to": date_to}

@app.post("/api/check-bestsellers")
async def check_bestsellers():
    """Проверяет бестселлеры (turn >= 2000) у которых запас < 45 дней и шлёт пуш в Telegram."""
    import httpx
    from collections import defaultdict
    conn = get_db()
    # Берём последние остатки по каждому SKU
    rows = conn.execute("""
        SELECT sku_name, stock_qty
        FROM stock_snapshots
        WHERE date = (SELECT MAX(date) FROM stock_snapshots)
    """).fetchall()
    # Берём продажи за последние 90 дней для расчёта дневных продаж
    sales = conn.execute("""
        SELECT sku_name, SUM(CASE WHEN doc_type='sale' THEN qty ELSE -qty END) as total_qty
        FROM sales_data
        WHERE date >= date('now', '-90 days')
        GROUP BY sku_name
    """).fetchall()
    conn.close()

    # Обе стороны приводим к базовому имени через _canon_name и СУММИРУЕМ:
    # раньше остаток брался по каждой строке снапшота (включая размерные
    # варианты «Имя (S)»), а продажи — по базе: сравнение остатка одного
    # размера с продажами всей базы давало ложные алерты и дубли по товару.
    sales_map = defaultdict(float)
    for r in sales:
        sales_map[_canon_name(r["sku_name"])] += r["total_qty"]

    stock_map = defaultdict(float)
    for r in rows:
        stock_map[_canon_name(r["sku_name"])] += r["stock_qty"]

    alerts = []
    for base, stock in stock_map.items():
        if stock <= 0:
            continue
        qty_90 = sales_map.get(base, 0)
        if qty_90 <= 0:
            continue
        daily = qty_90 / 90
        turn_rub = daily  # используем штуки/день для сравнения
        days_left = stock / daily
        # Только бестселлеры (продаётся хотя бы 1 шт в 2 дня) у которых < 45 дней запаса
        if daily >= 0.5 and days_left < 45:
            order_90 = max(0, round(daily * 90 - stock))
            alerts.append({
                "name": base,
                "stock": round(stock),
                "days_left": round(days_left),
                "daily": round(daily, 1),
                "order_90": order_90,
            })

    if not alerts:
        return {"sent": 0, "message": "Всё в порядке, критических остатков нет"}

    alerts.sort(key=lambda x: x["days_left"])
    lines = ["🚨 <b>Заканчиваются бестселлеры!</b>\n"]
    for a in alerts:
        lines.append(
            f"📦 <b>{a['name']}</b>\n"
            f"   Остаток: {a['stock']} шт · закончится через <b>{a['days_left']} дн.</b>\n"
            f"   К заказу на 90 дней: <b>{a['order_90']} шт</b>\n"
        )
    await tg_send("\n".join(lines))
    return {"sent": len(alerts), "alerts": alerts}


@app.get("/order")
def serve_order():
    if os.path.exists("order.html"):
        return FileResponse("order.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/turnover")
def serve_turnover():
    if os.path.exists("turnover.html"):
        return FileResponse("turnover.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/api/analytics-data")
def get_analytics_data():
    """Serve pre-built analytics JSON from disk. If missing or empty, build it first."""
    if os.path.exists(ANALYTICS_JSON_PATH) and os.path.getsize(ANALYTICS_JSON_PATH) > 100:
        # Дешёвая проверка целостности: корректный кэш всегда заканчивается на "}}".
        # Битый (оборванный/перемешанный) файл раньше проходил проверку по размеру
        # и раздавался клиентам с HTTP 200 до следующей пересборки.
        try:
            with open(ANALYTICS_JSON_PATH, "rb") as _f:
                _f.seek(-2, os.SEEK_END)
                _tail_ok = _f.read(2) == b"}}"
        except OSError:
            _tail_ok = False
        if _tail_ok:
            return FileResponse(ANALYTICS_JSON_PATH, media_type="application/json")
    # File missing or empty — delete and rebuild
    if os.path.exists(ANALYTICS_JSON_PATH):
        os.remove(ANALYTICS_JSON_PATH)
    # First run: build the file
    conn = get_db()
    rebuild_analytics_json(conn)
    conn.close()
    if os.path.exists(ANALYTICS_JSON_PATH):
        return FileResponse(ANALYTICS_JSON_PATH, media_type="application/json")
    # Fallback: return empty
    return {"dates": [], "stock": {}}

@app.post("/api/rebuild-analytics")
def trigger_rebuild():
    """Manually trigger analytics rebuild (admin use)."""
    conn = get_db()
    rebuild_analytics_json(conn)
    conn.close()
    return {"ok": True}

@app.post("/api/invalidate-cache")
def invalidate_cache():
    global _analytics_cache, _analytics_cache_key
    _analytics_cache = None
    _analytics_cache_key = None
    # Also remove disk cache so next request rebuilds it
    if os.path.exists(ANALYTICS_JSON_PATH):
        os.remove(ANALYTICS_JSON_PATH)
    return {"ok": True}

@app.get("/analytics")
def serve_analytics():
    if os.path.exists("analytics.html"):
        return FileResponse("analytics.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")


# ─── Costs ────────────────────────────────────────────────────────────────────
@app.get("/api/costs")
def get_costs():
    conn = get_db()
    rows = conn.execute("SELECT sku_base, cost FROM sku_costs").fetchall()
    conn.close()
    return {r["sku_base"]: r["cost"] for r in rows}

@app.post("/api/costs")
async def set_cost(data: dict):
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO sku_costs (sku_base, cost, updated_at) VALUES (?,?,?)",
                 (data["sku_base"], float(data.get("cost", 0)), datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"ok": True}

# ─── Adjustments ──────────────────────────────────────────────────────────────
@app.get("/api/adjustments")
def get_adjustments(project_id: str = ""):
    conn = get_db()
    rows = conn.execute("SELECT sku_base, qty_adj FROM sku_adjustments WHERE project_id=?", (project_id,)).fetchall()
    conn.close()
    return {r["sku_base"]: r["qty_adj"] for r in rows}

@app.post("/api/adjustments")
async def set_adjustment(data: dict):
    conn = get_db()
    adj = int(data.get("qty_adj", 0))
    pid = data.get("project_id", "")
    if adj == 0:
        conn.execute("DELETE FROM sku_adjustments WHERE project_id=? AND sku_base=?", (pid, data["sku_base"]))
    else:
        conn.execute("INSERT OR REPLACE INTO sku_adjustments (project_id, sku_base, qty_adj, updated_at) VALUES (?,?,?,?)",
                     (pid, data["sku_base"], adj, datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"ok": True}

def _raise_http(code: int, msg: str):
    # Замена assert в однострочных эндпоинтах: assert давал 500 вместо 400/404
    # и полностью отключался при запуске python -O.
    raise HTTPException(status_code=code, detail=msg)

@app.post("/api/paris/save")
async def save_paris_shipment(data: dict): import json as _j; rows = data.get("rows", []); _ = rows or _raise_http(400, "rows required"); total_qty = int(data.get("total", sum(int(r.get("qty",0)) for r in rows))); total_positions = len(set(r.get("en","") for r in rows)); conn = get_db(); cur = conn.execute("INSERT INTO paris_shipments (shipment_date, saved_at, items, total_qty, total_positions) VALUES (?,?,?,?,?)", (datetime.now().strftime("%Y-%m-%d"), datetime.now().isoformat()[:19], _j.dumps(rows, ensure_ascii=False), total_qty, total_positions)); conn.execute("DELETE FROM sku_adjustments WHERE project_id=?", ("paris-transfer",)); conn.commit(); new_id = cur.lastrowid; conn.close(); return {"ok": True, "id": new_id}
# ──── Order excluded ───────────────────────────────────────────────────────────
@app.get("/api/paris/list")
def list_paris_shipments(): conn = get_db(); rows = conn.execute("SELECT id, shipment_date, saved_at, total_qty, total_positions FROM paris_shipments ORDER BY id DESC").fetchall(); conn.close(); return [{"id":r[0],"shipment_date":r[1],"saved_at":r[2],"total_qty":r[3],"total_positions":r[4]} for r in rows]
@app.get("/api/paris/{shipment_id}")
def get_paris_shipment(shipment_id: int): import json as _j; conn = get_db(); row = conn.execute("SELECT id, shipment_date, saved_at, items, total_qty, total_positions FROM paris_shipments WHERE id=?", (shipment_id,)).fetchone(); conn.close(); _ = row or _raise_http(404, "Отгрузка не найдена"); return {"id":row[0],"shipment_date":row[1],"saved_at":row[2],"rows":_j.loads(row[3]),"total_qty":row[4],"total_positions":row[5]}

@app.post("/api/paris/{shipment_id}/restore")
def restore_paris_shipment(shipment_id: int):
    """Вернуть сохранённую отгрузку в заказ: количества ПРИБАВЛЯЮТСЯ к текущим
    инпутам «Привезти в Париж» (project paris-transfer), запись удаляется из истории."""
    import json as _j
    conn = get_db()
    row = conn.execute("SELECT items FROM paris_shipments WHERE id=?", (shipment_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Shipment not found")
    cur = {r[0]: int(r[1] or 0) for r in conn.execute(
        "SELECT sku_base, qty_adj FROM sku_adjustments WHERE project_id=?", ("paris-transfer",)).fetchall()}
    for r in _j.loads(row[0]):
        q = int(r.get("qty", 0) or 0)
        if q <= 0:
            continue
        size = str(r.get("size", "")).strip() or "One Size"  # старые отгрузки могли хранить пустой размер
        k = str(r.get("en", "")) + "||" + size
        cur[k] = cur.get(k, 0) + q
    now_iso = datetime.now().isoformat()[:19]
    for k, v in cur.items():
        if v > 0:
            conn.execute("INSERT OR REPLACE INTO sku_adjustments (project_id, sku_base, qty_adj, updated_at) VALUES (?,?,?,?)",
                         ("paris-transfer", k, v, now_iso))
    conn.execute("DELETE FROM paris_shipments WHERE id=?", (shipment_id,))
    conn.commit()
    conn.close()
    return {"ok": True, "restored": {k: v for k, v in cur.items() if v > 0}}
    
@app.get("/api/excluded")
def get_excluded(project_id: str = ""):
    conn = get_db()
    rows = conn.execute("SELECT sku_base FROM order_excluded WHERE project_id=?", (project_id,)).fetchall()
    conn.close()
    return [r["sku_base"] for r in rows]

@app.post("/api/excluded")
async def add_excluded(data: dict):
    conn = get_db()
    pid = data.get("project_id", "")
    conn.execute("INSERT OR IGNORE INTO order_excluded (project_id, sku_base, excluded_at) VALUES (?,?,?)",
                 (pid, data["sku_base"], datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"ok": True}

@app.delete("/api/excluded/{sku_base}")
def remove_excluded(sku_base: str, project_id: str = ""):
    conn = get_db()
    conn.execute("DELETE FROM order_excluded WHERE project_id=? AND sku_base=?", (project_id, sku_base))
    conn.commit(); conn.close()
    return {"ok": True}

# ─── Order added (possible→active) ───────────────────────────────────────────
@app.get("/api/order-added")
def get_order_added(project_id: str = ""):
    conn = get_db()
    rows = conn.execute("SELECT sku_base FROM order_added WHERE project_id=?", (project_id,)).fetchall()
    conn.close()
    return [r["sku_base"] for r in rows]

@app.post("/api/order-added")
async def add_order_added(data: dict):
    conn = get_db()
    pid = data.get("project_id", "")
    conn.execute("INSERT OR IGNORE INTO order_added (project_id, sku_base, added_at) VALUES (?,?,?)",
                 (pid, data["sku_base"], datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"ok": True}

# ─── Projects ─────────────────────────────────────────────────────────────────
@app.get("/api/projects/{project_id}/data")
def get_project_data(project_id: str):
    """Load saved project state: adjustments, excluded, added."""
    conn = get_db()
    adj = {r["sku_base"]: r["qty_adj"] for r in conn.execute(
        "SELECT sku_base, qty_adj FROM sku_adjustments WHERE project_id=?", (project_id,)).fetchall()}
    excl = [r["sku_base"] for r in conn.execute(
        "SELECT sku_base FROM order_excluded WHERE project_id=?", (project_id,)).fetchall()]
    added = [r["sku_base"] for r in conn.execute(
        "SELECT sku_base FROM order_added WHERE project_id=?", (project_id,)).fetchall()]
    conn.close()
    return {"adjustments": adj, "excluded": excl, "added": added}

@app.post("/api/projects/{project_id}/data")
async def save_project_data(project_id: str, data: dict):
    """Save full project state at once: adjustments, excluded, added."""
    conn = get_db()
    now = datetime.now().isoformat()
    # Replace adjustments
    conn.execute("DELETE FROM sku_adjustments WHERE project_id=?", (project_id,))
    for base, qty in (data.get("adjustments") or {}).items():
        if int(qty) != 0:
            conn.execute("INSERT INTO sku_adjustments (project_id,sku_base,qty_adj,updated_at) VALUES (?,?,?,?)",
                         (project_id, base, int(qty), now))
    # Replace excluded
    conn.execute("DELETE FROM order_excluded WHERE project_id=?", (project_id,))
    for base in (data.get("excluded") or []):
        conn.execute("INSERT INTO order_excluded (project_id,sku_base,excluded_at) VALUES (?,?,?)",
                     (project_id, base, now))
    # Replace added
    conn.execute("DELETE FROM order_added WHERE project_id=?", (project_id,))
    for base in (data.get("added") or []):
        conn.execute("INSERT INTO order_added (project_id,sku_base,added_at) VALUES (?,?,?)",
                     (project_id, base, now))
    conn.commit(); conn.close()
    return {"ok": True}

@app.get("/api/projects")
def list_projects():
    conn = get_db()
    rows = conn.execute("SELECT id, name, arrival_date, created_at FROM projects ORDER BY created_at DESC").fetchall()
    conn.close()
    return [{"id": r["id"], "name": r["name"], "date": r["arrival_date"]} for r in rows]

@app.post("/api/projects")
async def upsert_project(data: dict):
    import uuid as _uuid
    conn = get_db()
    pid = data.get("id") or _uuid.uuid4().hex[:8]
    conn.execute("INSERT OR REPLACE INTO projects (id, name, arrival_date, created_at) VALUES (?,?,?,?)",
                 (pid, data["name"], data["date"], datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"id": pid, "name": data["name"], "date": data["date"]}

@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    conn = get_db()
    for tbl in ("sku_adjustments", "order_excluded", "order_added"):
        conn.execute(f"DELETE FROM {tbl} WHERE project_id=?", (project_id,))
    conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
    conn.commit(); conn.close()
    return {"ok": True}


# ─── Turnover data: pre-computed per-SKU stats (fast) ────────────────────────
TURNOVER_JSON_PATH = "/data/turnover_cache.json"

# Результат валидации turnover-кэша, привязанный к mtime файла.
# Раньше на КАЖДЫЙ запрос выполнялся json.load всего файла (десятки МБ
# разворачивались в память при каждой загрузке любой из 4 страниц) —
# параллельные запросы давали пики RSS на инстансе, уже падавшем по OOM.
_turnover_valid = {"mtime": None, "ok": False}

@app.get("/api/turnover-data")
def get_turnover_data():
    """Serve pre-computed compact turnover stats from disk."""
    if os.path.exists(TURNOVER_JSON_PATH) and os.path.getsize(TURNOVER_JSON_PATH) > 100:
        # Валидация: кэш обязан содержать И dis, И nq (данные о продажах).
        # Полная проверка json.load'ом выполняется один раз на версию файла
        # (по mtime); повторные запросы отдают файл без парсинга.
        try:
            _mtime = os.path.getmtime(TURNOVER_JSON_PATH)
            if _turnover_valid["mtime"] != _mtime:
                import json as _j
                with open(TURNOVER_JSON_PATH, "r", encoding="utf-8") as _f:
                    _sample = _j.load(_f)
                _skus = _sample.get("skus", {})
                _first = next(iter(_skus.values()), {}) if _skus else {}
                _turnover_valid["ok"] = (_sample.get("dwv") == 7) and not (
                    _skus and ("dis" not in _first or "nq" not in _first
                               or "nris" not in _first))
                _turnover_valid["mtime"] = _mtime
                del _sample, _skus, _first
            if _turnover_valid["ok"]:
                return FileResponse(TURNOVER_JSON_PATH, media_type="application/json")
            os.remove(TURNOVER_JSON_PATH)
            _turnover_valid["mtime"] = None
        except Exception:
            pass
    # Кэш отсутствует/деградирован — полная пересборка из БД (пишет оба кэша
    # со всеми полями, включая nq/nr/nris/nqis).
    conn = get_db()
    rebuild_analytics_json(conn)
    conn.close()
    if os.path.exists(TURNOVER_JSON_PATH):
        return FileResponse(TURNOVER_JSON_PATH, media_type="application/json")
    return {"dates": [], "skus": {}}

@app.get("/sales")
def serve_sales():
    if os.path.exists("sales.html"):
        return FileResponse("sales.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/api/sales-monthly")
def get_sales_monthly(month: Optional[str] = None):
    """Monthly sales by canonical SKU with size breakdown, sorted by net revenue."""
    conn = get_db()
    # Available months
    months = [r[0] for r in conn.execute(
        "SELECT DISTINCT substr(date,1,7) as m FROM sales_data ORDER BY m DESC"
    ).fetchall()]
    if not months:
        conn.close()
        return {"months": [], "month": None,
                "summary": {"sales": 0, "returns": 0, "net": 0, "sales_qty": 0, "returns_qty": 0},
                "items": []}
    if not month or month not in months:
        month = months[0]
    rows = conn.execute(
        "SELECT sku_name, doc_type, SUM(qty) as qty, SUM(revenue) as rev "
        "FROM sales_data WHERE substr(date,1,7)=? GROUP BY sku_name, doc_type",
        (month,)
    ).fetchall()
    conn.close()

    bases = {}
    for r in rows:
        sku = r["sku_name"]
        base = _canon_name(sku)
        is_sale = r["doc_type"] == "sale"
        qty = r["qty"] or 0
        rev = r["rev"] or 0
        if base not in bases:
            bases[base] = {"sale_rev": 0, "sale_qty": 0, "ret_rev": 0, "ret_qty": 0, "sizes": {}}
        if is_sale:
            bases[base]["sale_rev"] += rev; bases[base]["sale_qty"] += qty
        else:
            bases[base]["ret_rev"] += rev; bases[base]["ret_qty"] += qty
        # size handling
        stripped = _strip_size(sku)
        if stripped != sku:
            size_raw = sku[len(stripped):].strip()   # e.g. "(L)"
            canonical_base = _canon_name(sku)
            size_key = size_raw
            if size_key not in bases[canonical_base]["sizes"]:
                bases[canonical_base]["sizes"][size_key] = {"sale_rev": 0, "sale_qty": 0, "ret_rev": 0, "ret_qty": 0}
            sz = bases[canonical_base]["sizes"][size_key]
            if is_sale: sz["sale_rev"] += rev; sz["sale_qty"] += qty
            else:       sz["ret_rev"]  += rev; sz["ret_qty"]  += qty

    total_sales = sum(d["sale_rev"] for d in bases.values())
    total_returns = sum(d["ret_rev"] for d in bases.values())
    total_sales_qty = sum(d["sale_qty"] for d in bases.values())
    total_returns_qty = sum(d["ret_qty"] for d in bases.values())

    items = []
    for base, d in bases.items():
        net = d["sale_rev"] - d["ret_rev"]
        sizes = sorted([
            {"name": sk, "sale_rev": sv["sale_rev"], "sale_qty": sv["sale_qty"],
             "ret_rev": sv["ret_rev"], "ret_qty": sv["ret_qty"],
             "net": sv["sale_rev"] - sv["ret_rev"]}
            for sk, sv in d["sizes"].items()
        ], key=lambda x: x["net"], reverse=True)
        items.append({
            "base": base, "sale_rev": d["sale_rev"], "sale_qty": d["sale_qty"],
            "ret_rev": d["ret_rev"], "ret_qty": d["ret_qty"], "net": net, "sizes": sizes
        })
    items.sort(key=lambda x: x["net"], reverse=True)

    return {
        "months": months, "month": month,
        "summary": {"sales": total_sales, "returns": total_returns,
                    "net": total_sales - total_returns,
                    "sales_qty": total_sales_qty, "returns_qty": total_returns_qty},
        "items": items
    }

@app.get("/forecast")
def serve_forecast():
    if os.path.exists("forecast.html"):
        return FileResponse("forecast.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/transfers")
def serve_transfers():
    if os.path.exists("transfers.html"):
        return FileResponse("transfers.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/sizes")
def serve_sizes():
    if os.path.exists("sizes.html"):
        return FileResponse("sizes.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/budget")
def serve_budget():
    if os.path.exists("budget.html"):
        return FileResponse("budget.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/revenue")
def serve_revenue():
    if os.path.exists("revenue.html"):
        return FileResponse("revenue.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")

@app.get("/api/revenue-data")
def get_revenue_data():
    """Gross sales and returns per SKU base name, with per-size breakdown."""
    conn = get_db()
    rows = conn.execute("""
        SELECT sku_name,
            SUM(CASE WHEN doc_type='sale'   THEN qty     ELSE 0 END) as sale_qty,
            SUM(CASE WHEN doc_type='sale'   THEN revenue ELSE 0 END) as sale_rev,
            SUM(CASE WHEN doc_type='return' THEN qty     ELSE 0 END) as ret_qty,
            SUM(CASE WHEN doc_type='return' THEN revenue ELSE 0 END) as ret_rev
        FROM sales_data
        GROUP BY sku_name
    """).fetchall()
    conn.close()
    skus = {}
    for r in rows:
        base = _canon_name(r["sku_name"])
        if base not in skus:
            skus[base] = {"sale_qty": 0, "sale_rev": 0, "ret_qty": 0, "ret_rev": 0, "sizes": {}}
        skus[base]["sale_qty"] += r["sale_qty"] or 0
        skus[base]["sale_rev"] += r["sale_rev"] or 0
        skus[base]["ret_qty"]  += r["ret_qty"]  or 0
        skus[base]["ret_rev"]  += r["ret_rev"]  or 0
        if r["sku_name"] != base:
            skus[base]["sizes"][r["sku_name"]] = {
                "sale_qty": r["sale_qty"] or 0,
                "sale_rev": r["sale_rev"] or 0,
                "ret_qty":  r["ret_qty"]  or 0,
                "ret_rev":  r["ret_rev"]  or 0,
            }
    return skus

def _parse_stock_xlsx(path):
    """Аналог xlrd-ветки для .xlsx через openpyxl: (report_date, rows, warehouse)."""
    import openpyxl, re as _rx
    from datetime import date as _date, datetime as _dtm
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb[wb.sheetnames[0]]
    grid = [[c for c in row] for row in ws.iter_rows(values_only=True)]
    wb.close()
    warehouse = None
    d_na_moment = d_otchet = d_any = None
    header_row = name_col = stock_col = None
    for i, row in enumerate(grid[:25]):
        strs = [("" if v is None else str(v)).strip() for v in row]
        for j, s in enumerate(strs):
            if s == "склад:" and j + 1 < len(strs) and not warehouse:
                warehouse = strs[j + 1]
            sl = s.lower()
            if "на момент" in sl or "отчет создан" in sl or "отчёт создан" in sl:
                for cand_idx in (j, j + 1, j + 2):
                    if cand_idx >= len(row): break
                    cv = row[cand_idx]
                    d = None
                    if isinstance(cv, (_dtm, _date)):
                        d = cv.strftime("%Y-%m-%d")
                    elif cv is not None:
                        d = _try_parse_date_str(str(cv).strip(), _rx)
                    if d:
                        if "на момент" in sl and d_na_moment is None: d_na_moment = d
                        elif d_otchet is None: d_otchet = d
                        break
            elif isinstance(row[j], (_dtm, _date)) and d_any is None:
                d_any = row[j].strftime("%Y-%m-%d")
        if header_row is None and any("аименование" in v for v in strs):
            header_row = i
            for j, v in enumerate(strs):
                if "аименование" in v: name_col = j
                if "статок" in v and "умм" not in v.lower(): stock_col = j
    report_date = d_na_moment or d_otchet or d_any or _date.today().strftime("%Y-%m-%d")
    if header_row is None or name_col is None or stock_col is None:
        raise ValueError("Не найдена таблица с остатками (нет колонки Наименование/Остаток)")
    rows = []
    for row in grid[header_row + 1:]:
        if name_col >= len(row): continue
        name = ("" if row[name_col] is None else str(row[name_col])).strip()
        if not name or name in ("nan", "Наименование", "None"): continue
        try: qty = float(row[stock_col]) if stock_col < len(row) and row[stock_col] is not None else 0.0
        except Exception: qty = 0.0
        if qty <= 0: continue
        rows.append({"sku_name": name, "stock_qty": qty})
    if not rows:
        raise ValueError("Таблица пустая")
    return report_date, rows, warehouse

@app.post("/api/parse-stock")
def parse_stock_file(file: UploadFile = File(...)):
    # def (не async): синхронный xlrd/csv-парсинг уходит в threadpool,
    # не блокируя event loop единственного воркера.
    import csv, io, tempfile as _tmp
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Файл больше 25 МБ — это не похоже на выгрузку МойСклада")
    ext = (file.filename or "").rsplit(".", 1)[-1].lower()
    warehouse = None
    report_date = None
    items = {}
    if ext in ("xls", "xlsx"):
        with _tmp.NamedTemporaryFile(suffix="." + ext, delete=False) as tf:
            tf.write(raw); tmp_path = tf.name
        try:
            if ext == "xlsx":
                # xlrd >= 2.0 не читает .xlsx (в requirements версия не запинена),
                # поэтому .xlsx стабильно падал с «Ошибка чтения XLS». Читаем openpyxl.
                report_date, rows, warehouse = _parse_stock_xlsx(tmp_path)
            else:
                import xlrd
                book = xlrd.open_workbook(tmp_path)
                sheet = book.sheet_by_index(0)
                # Extract warehouse name
                for i in range(min(20, sheet.nrows)):
                    for j in range(sheet.ncols):
                        if str(sheet.cell_value(i, j)).strip() == "склад:" and j+1 < sheet.ncols:
                            warehouse = str(sheet.cell_value(i, j+1)).strip()
                # Use robust parse_xls for date + rows (дата не критична —
                # в снапшоты этот путь не пишет; ревью 18.08)
                report_date, rows = parse_xls(tmp_path, strict_date=False)
            for r in rows:
                if r["stock_qty"] > 0:
                    items[r["sku_name"]] = items.get(r["sku_name"], 0) + int(r["stock_qty"])
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Ошибка чтения XLS: {e}")
        finally:
            if os.path.exists(tmp_path): os.unlink(tmp_path)
    else:
        text = None
        for enc in ("utf-8", "cp1251", "latin-1"):
            try: text = raw.decode(enc); break
            except: continue
        if not text:
            raise HTTPException(status_code=400, detail="Не удалось декодировать CSV")
        import re as _re2
        all_rows = list(csv.reader(io.StringIO(text)))
        for row in all_rows:
            for i, cell in enumerate(row):
                if cell.strip() == "склад:" and i+1 < len(row) and not warehouse:
                    warehouse = row[i+1].strip()
                if "отчет создан" in cell.lower() and i+1 < len(row) and not report_date:
                    m = _re2.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", row[i+1])
                    if m: report_date = f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
        hdr = nc = qc = None
        for i, row in enumerate(all_rows):
            if "Наименование" in row:
                hdr = i; nc = row.index("Наименование")
                qc = next((j for j,c in enumerate(row) if c.strip()=="Остаток"), None); break
        if hdr is None: raise HTTPException(400, "Нет колонки Наименование")
        for row in all_rows[hdr+1:]:
            if len(row) <= nc: continue
            name = row[nc].strip()
            if not name: continue
            if qc is None or qc >= len(row): continue
            try: qty = float(row[qc].replace(",",".").replace("\xa0",""))
            except: continue
            if qty > 0: items[name] = items.get(name, 0) + int(qty)
    return {"warehouse": warehouse or "Склад", "items": items, "report_date": report_date}

@app.post("/api/transfers/save")
async def save_transfers_snapshot(payload: dict):
    import json as _j
    rd = payload.get("report_date")
    if not rd: raise HTTPException(400, "report_date required")
    conn = get_db()
    try:
        conn.execute("INSERT OR REPLACE INTO transfers_snapshots (report_date,saved_at,warehouses,data) VALUES(?,?,?,?)",
            (rd, datetime.now().isoformat()[:19],
             _j.dumps(payload.get("warehouses",[]), ensure_ascii=False),
             _j.dumps(payload.get("data",{}), ensure_ascii=False, separators=(",",":"))));
        conn.commit(); return {"ok": True, "report_date": rd}
    finally: conn.close()

@app.get("/api/transfers/list")
def list_transfers():
    import json as _j
    conn = get_db()
    try:
        rows = conn.execute("SELECT report_date,saved_at,warehouses FROM transfers_snapshots ORDER BY report_date DESC").fetchall()
        return [{"report_date":r[0],"saved_at":r[1],"warehouses":_j.loads(r[2])} for r in rows]
    finally: conn.close()

@app.get("/api/transfers/{report_date}")
def get_transfers(report_date: str):
    import json as _j
    conn = get_db()
    try:
        row = conn.execute("SELECT report_date,saved_at,warehouses,data FROM transfers_snapshots WHERE report_date=?",(report_date,)).fetchone()
        if not row: raise HTTPException(404,"Not found")
        return {"report_date":row[0],"saved_at":row[1],"warehouses":_j.loads(row[2]),"data":_j.loads(row[3])}
    finally: conn.close()

@app.delete("/api/transfers/{report_date}")
def del_transfers(report_date: str, request: _Req):
    _check_db_key(request)  # аудит 18.08: анонимное удаление снапшотов перемещений
    conn = get_db()
    try:
        conn.execute("DELETE FROM transfers_snapshots WHERE report_date=?",(report_date,)); conn.commit(); return {"ok":True}
    finally: conn.close()


@app.delete("/api/stocks/date/{date_str}")
def delete_stocks_for_date(date_str: str, request: _Req):
    """Delete all stock records for a specific date so files can be re-uploaded."""
    _check_db_key(request)  # аудит 18.08: стирание истории было открыто анонимно
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) as c FROM stock_snapshots WHERE date=?", (date_str,)).fetchone()["c"]
    conn.execute("DELETE FROM stock_snapshots WHERE date=?", (date_str,))
    conn.commit(); conn.close()
    # Invalidate caches
    global _analytics_cache, _analytics_cache_key
    _analytics_cache = None; _analytics_cache_key = None
    import os
    if os.path.exists(ANALYTICS_JSON_PATH): os.remove(ANALYTICS_JSON_PATH)
    if os.path.exists(TURNOVER_JSON_PATH): os.remove(TURNOVER_JSON_PATH)
    return {"ok": True, "deleted": count, "date": date_str}

@app.post("/api/admin/clear-sales")
def clear_sales_data(request: _Req):
    """Delete all sales_data rows so CSVs can be re-uploaded cleanly.
    Защищён тем же ключом, что /api/db/* (X-DB-Key): эндпоинт стирает ВСЮ
    историю продаж и не должен быть доступен любому, кто знает URL."""
    _check_db_key(request)
    conn = get_db()
    try:
        # Раньше здесь был SELECT по несуществующей колонке row_id —
        # эндпоинт всегда падал с 500, а соединение не закрывалось.
        all_ = conn.execute("SELECT COUNT(*) as c FROM sales_data").fetchone()["c"]
        conn.execute("DELETE FROM sales_data")
        conn.commit()
    finally:
        conn.close()
    return {"deleted": all_, "message": "Залейте CSV заново."}

# ===================== ЯНДЕКС МАРКЕТ =====================
# Данные из финансового отчёта «По заказам» (united_orders_*.xlsx)
# Листы: «Услуги и маржа по заказам» (заказ + все услуги Маркета),
#        «Транзакции по заказам и товарам» (потоварные строки, 1 строка = 1 шт)
import json as _json

def _init_yandex():
    conn = get_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS ym_orders (
        order_id TEXT PRIMARY KEY,
        date TEXT,
        status TEXT,
        price REAL DEFAULT 0,
        services REAL DEFAULT 0,
        svc_json TEXT DEFAULT '{}')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ym_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id TEXT,
        date TEXT,
        sku TEXT,
        name TEXT,
        price REAL DEFAULT 0,
        status TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ym_money (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id TEXT,
        kind TEXT,
        amount REAL DEFAULT 0,
        pp_date TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ym_money_date ON ym_money(pp_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ym_money_order ON ym_money(order_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ym_items_order ON ym_items(order_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ym_orders_date ON ym_orders(date)")
    conn.commit(); conn.close()

_init_yandex()

YM_SERVICES = [
    "Размещение товаров на витрине",
    "Складская обработка",
    "Программа лояльности и отзывы",
    "Буст продаж",
    "Рассрочка",
    "Доставка покупателю",
    "Доставка (средняя миля)",
    "Экспресс-доставка покупателю",
    "Доставка из-за рубежа",
    "Приём платежа покупателя",
    "Перевод платежа покупателя",
    "Организация забора заказов",
    "Обработка заказов в СЦ или ПВЗ",
    "Вывоз со склада, СЦ, ПВЗ",
    "Хранение невыкупов и возвратов",
    "Обработка заказов на складе",
    "Вознаграждение за продажу товара",
]

def _ym_date(v):
    s = str(v or "").strip()
    m = _re.match(r"(\d{2})\.(\d{2})\.(\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = _re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return s[:10]
    return None

def _ym_num(v):
    if v is None or v == "":
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0

_YM_SIZE_RE = _re.compile(r"[\s,]+(?:XS|S|M|L|XL|XXL|XXXL|2XL|3XL|4XL|One\s?Size|ONE\s?SIZE|OS|\d{2}(?:-\d{2})?|\d{3}-\d{3})\s*$", _re.I)
def _ym_base(n):
    """Яндекс-название -> каноническое имя: убираем бренд, размеры и рост в конце."""
    n = _re.sub(r"\s*Chernim\s*Cherno\s*", " ", str(n or ""), flags=_re.I)
    prev = None
    while prev != n:
        prev = n
        n = _re.sub(r"\s*\([^)]*\)\s*$", "", n).strip()
        n = _YM_SIZE_RE.sub("", n).strip().rstrip(",")
    n = _re.sub(r"\s{2,}", " ", n).strip()
    return _canon_name(n) if n else n

def _ym_cls(status):
    s = str(status or "")
    if s.startswith("Доставлен"):
        return "delivered"
    if "Невыкуп" in s:
        return "nonbuyout"
    if "Возврат" in s:
        return "return"
    if s in ("Отменён", "Отменен", "Удалён", "Удален"):
        return "cancel"
    return "transit"

def _ym_find_header(ws, first_col_value, max_scan=20):
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=max_scan, values_only=True), start=1):
        if row and str(row[0] or "").strip() == first_col_value:
            return i, [str(c or "").strip() for c in row]
    return None, None

@app.post("/api/yandex/upload")
def yandex_upload(file: UploadFile = File(...)):
    """def (не async): тяжёлый разбор openpyxl уходит в threadpool и не блокирует
    event loop единственного воркера — раньше на время парсинга большого отчёта
    (десятки секунд) весь сайт переставал отвечать."""
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Файл больше 25 МБ — это не похоже на выгрузку МойСклада")
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp.write(raw); tmp.close()
    try:
        return _yandex_upload_parse(tmp.name)
    finally:
        # Гарантированная уборка: раньше неожиданное исключение при разборе
        # (например, переименованная колонка) оставляло копию отчёта в /tmp.
        try: os.unlink(tmp.name)
        except OSError: pass

def _yandex_upload_parse(_tmp_path):
    import openpyxl, warnings as _w
    from types import SimpleNamespace
    _w.filterwarnings("ignore")
    tmp = SimpleNamespace(name=_tmp_path)  # тело ниже ссылается на tmp.name
    try:
        wb = openpyxl.load_workbook(tmp.name, data_only=True)
    except Exception as e:
        return {"error": f"Не удалось открыть файл: {e}"}
    need = ["Услуги и маржа по заказам", "Транзакции по заказам и товарам"]
    if any(s not in wb.sheetnames for s in need):
        os.unlink(tmp.name)
        return {"error": "Это не отчёт «По заказам» из кабинета Маркета (нет нужных листов)"}

    # ---- Лист услуг: заказ → все услуги ----
    ws = wb["Услуги и маржа по заказам"]
    hrow, hdr = _ym_find_header(ws, "ID бизнес-аккаунта")
    if not hrow:
        os.unlink(tmp.name)
        return {"error": "Не найдена шапка листа «Услуги и маржа по заказам»"}
    def col(name_part):
        for i, h in enumerate(hdr):
            if h.startswith(name_part):
                return i
        return None
    c_order = col("Номер заказа"); c_status = col("Статус заказа")
    c_date = col("Дата оформления"); c_total = col("Все услуги Маркета")
    c_price = col("Цена продажи")
    _miss = [n for n, i in (("Номер заказа", c_order), ("Статус заказа", c_status),
                            ("Дата оформления", c_date), ("Все услуги Маркета", c_total),
                            ("Цена продажи", c_price)) if i is None]
    if _miss:
        # Раньше отсутствующая колонка давала TypeError → HTTP 500 без объяснения
        return {"error": "Лист «Услуги и маржа по заказам»: не найдены колонки: "
                + ", ".join(_miss) + ". Похоже, Маркет изменил формат отчёта."}
    svc_cols = {}
    for s in YM_SERVICES:
        i = col(s)
        if i is not None:
            svc_cols[s] = i

    orders = {}
    for row in ws.iter_rows(min_row=hrow + 1, values_only=True):
        oid = row[c_order]
        if oid is None:
            continue
        oid = str(oid).split(".")[0]
        svc = {}
        for name, i in svc_cols.items():
            v = _ym_num(row[i])
            if v:
                svc[name] = round(v, 2)
        orders[oid] = {
            "date": _ym_date(row[c_date]),
            "status": str(row[c_status] or ""),
            "price": _ym_num(row[c_price]),
            "services": _ym_num(row[c_total]),
            "svc": svc,
        }

    # ---- Лист транзакций: потоварные строки ----
    ws2 = wb["Транзакции по заказам и товарам"]
    hrow2, hdr2 = _ym_find_header(ws2, "ID бизнес-аккаунта")
    if not hrow2:
        os.unlink(tmp.name)
        return {"error": "Не найдена шапка листа «Транзакции по заказам и товарам»"}
    def col2(name_part):
        for i, h in enumerate(hdr2):
            if h.startswith(name_part):
                return i
        return None
    t_order = col2("Номер заказа"); t_date = col2("Дата оформления")
    t_sku = col2("Ваш SKU"); t_name = col2("Название товара")
    t_price = col2("Цена продажи"); t_status = col2("Статус товара")
    _miss2 = [n for n, i in (("Номер заказа", t_order), ("Дата оформления", t_date),
                             ("Ваш SKU", t_sku), ("Название товара", t_name),
                             ("Цена продажи", t_price), ("Статус товара", t_status)) if i is None]
    if _miss2 or hrow2 < 2:
        return {"error": "Лист «Транзакции по заказам и товарам»: неожиданный формат"
                + (": нет колонок " + ", ".join(_miss2) if _miss2 else "")
                + ". Похоже, Маркет изменил формат отчёта."}

    # Группы платёжных колонок: (колонка суммы, колонка даты п/п, колонка даты реестра, тип)
    pay_groups = []
    grp_hdr = [str(c or "").strip() for c in next(ws2.iter_rows(min_row=hrow2 - 1, max_row=hrow2 - 1, values_only=True))]
    cur = ""
    sub = hdr2
    KIND = {"Платёж покупателя": "payment", "Платёж за скидку Маркета": "comp_market",
            "Платёж за скидку по бонусам СберСпасибо": "comp_sber", "Платёж за скидку Яндекс Плюс": "comp_plus",
            "Возврат платежа покупателя": "refund", "Возврат платежа за скидку Маркета": "refund_market",
            "Возврат платежа за скидку по бонусам СберСпасибо": "refund_sber",
            "Возврат платежа за скидку Яндекс Плюс": "refund_plus"}
    for i, g in enumerate(grp_hdr):
        if g:
            cur = g
        if sub[i].startswith("Сумма платежа") or sub[i].startswith("Сумма возврата") or sub[i].startswith("Удержанная сумма"):
            kind = KIND.get(cur, "withheld" if sub[i].startswith("Удержанная") else None)
            if kind:
                pay_groups.append((i, i + 2, i + 4, kind))

    items = []
    money = []
    for row in ws2.iter_rows(min_row=hrow2 + 2, values_only=True):
        oid = row[t_order]
        if oid is None:
            continue
        oid = str(oid).split(".")[0]
        name = str(row[t_name] or "").strip()
        if not name:
            continue
        d = _ym_date(row[t_date]) or (orders.get(oid) or {}).get("date")
        items.append((oid, d, str(row[t_sku] or "").strip(), name,
                      _ym_num(row[t_price]), str(row[t_status] or "")))
        for ci, di, ri, kind in pay_groups:
            v = _ym_num(row[ci])
            if v:
                pd = _ym_date(row[di]) or _ym_date(row[ri])
                if pd:
                    money.append((oid, kind, v, pd))
    os.unlink(tmp.name)

    if not orders or not items:
        return {"error": "В отчёте не нашлось данных"}

    conn = get_db()
    # Чистим по ОБЪЕДИНЕНИЮ заказов из обоих листов (редактура 18.08): раньше
    # DELETE шёл только по заказам листа «Услуги и маржа», а строки ym_items/
    # ym_money заказов, живущих только в «Транзакциях», при повторной загрузке
    # того же отчёта дублировались.
    oids = sorted(set(orders) | {it[0] for it in items} | {m[0] for m in money})
    ord_oids = list(orders.keys())  # ym_orders чистим только по листу «Услуги» —
    # иначе заказ, попавший в новый отчёт лишь строкой возврата в «Транзакциях»,
    # потерял бы свои дату/статус/услуги без повторной вставки.
    CH = 500
    for i in range(0, len(ord_oids), CH):
        chunk = ord_oids[i:i + CH]
        ph = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM ym_orders WHERE order_id IN ({ph})", chunk)
    for i in range(0, len(oids), CH):
        chunk = oids[i:i + CH]
        ph = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM ym_items WHERE order_id IN ({ph})", chunk)
    conn.executemany(
        "INSERT OR REPLACE INTO ym_orders (order_id, date, status, price, services, svc_json) VALUES (?,?,?,?,?,?)",
        [(o, d["date"], d["status"], d["price"], d["services"], _json.dumps(d["svc"], ensure_ascii=False))
         for o, d in orders.items()])
    conn.executemany(
        "INSERT INTO ym_items (order_id, date, sku, name, price, status) VALUES (?,?,?,?,?,?)",
        items)
    for i in range(0, len(oids), CH):
        chunk = oids[i:i + CH]
        ph = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM ym_money WHERE order_id IN ({ph})", chunk)
    conn.executemany(
        "INSERT INTO ym_money (order_id, kind, amount, pp_date) VALUES (?,?,?,?)",
        money)
    conn.commit()
    dates = sorted([d["date"] for d in orders.values() if d["date"]])
    conn.close()
    return {"ok": True, "orders": len(orders), "items": len(items),
            "date_from": dates[0] if dates else None, "date_to": dates[-1] if dates else None}

@app.get("/api/yandex/summary")
def yandex_summary(month: Optional[str] = None):
    conn = get_db()
    months = [r[0] for r in conn.execute(
        "SELECT DISTINCT substr(date,1,7) m FROM ym_orders WHERE date IS NOT NULL ORDER BY m DESC").fetchall()]
    if not months:
        conn.close()
        return {"months": [], "month": None, "summary": None, "services": [], "items": []}
    sel_all = (month == "all")
    if not sel_all and (not month or month not in months):
        month = months[0]

    if sel_all:
        orows = conn.execute("SELECT * FROM ym_orders").fetchall()
        irows = conn.execute("SELECT * FROM ym_items").fetchall()
    else:
        orows = conn.execute("SELECT * FROM ym_orders WHERE substr(date,1,7)=?", (month,)).fetchall()
        irows = conn.execute(
            "SELECT i.* FROM ym_items i JOIN ym_orders o ON o.order_id=i.order_id WHERE substr(o.date,1,7)=?",
            (month,)).fetchall()
    costs = {r["sku_base"]: r["cost"] for r in conn.execute("SELECT sku_base, cost FROM sku_costs").fetchall()}
    conn.close()

    # Аллокация услуг заказа на товары пропорционально цене
    order_items = {}
    for it in irows:
        order_items.setdefault(it["order_id"], []).append(it)

    svc_totals = {}
    total_services = 0.0
    for o in orows:
        total_services += o["services"] or 0
        for k, v in _json.loads(o["svc_json"] or "{}").items():
            svc_totals[k] = svc_totals.get(k, 0) + v

    skus = {}
    tot = {"delivered_qty": 0, "delivered_rev": 0.0, "nonbuyout_qty": 0, "nonbuyout_rev": 0.0,
           "return_qty": 0, "return_rev": 0.0, "cancel_qty": 0, "transit_qty": 0}

    omap = {o["order_id"]: o for o in orows}
    for oid, its in order_items.items():
        o = omap.get(oid)
        osvc = (o["services"] or 0) if o else 0
        psum = sum(max(i["price"] or 0, 0) for i in its)
        for it in its:
            share = ((it["price"] or 0) / psum) if psum > 0 else (1.0 / len(its))
            alloc = osvc * share
            base = _ym_base(it["name"])
            s = skus.setdefault(base, {
                "base": base, "delivered_qty": 0, "delivered_rev": 0.0,
                "nonbuyout_qty": 0, "return_qty": 0, "cancel_qty": 0, "transit_qty": 0,
                "services": 0.0})
            s["services"] += alloc
            cls = _ym_cls(it["status"])
            price = it["price"] or 0
            if cls == "delivered":
                s["delivered_qty"] += 1; s["delivered_rev"] += price
                tot["delivered_qty"] += 1; tot["delivered_rev"] += price
            elif cls == "nonbuyout":
                s["nonbuyout_qty"] += 1
                tot["nonbuyout_qty"] += 1; tot["nonbuyout_rev"] += price
            elif cls == "return":
                s["return_qty"] += 1
                tot["return_qty"] += 1; tot["return_rev"] += price
            elif cls == "cancel":
                s["cancel_qty"] += 1; tot["cancel_qty"] += 1
            else:
                s["transit_qty"] += 1; tot["transit_qty"] += 1

    items_out = []
    total_cost = 0.0
    no_cost = 0
    for base, s in skus.items():
        cost = costs.get(base) or 0
        cost_total = cost * s["delivered_qty"]
        profit = s["delivered_rev"] - s["services"] - cost_total
        attempted = s["delivered_qty"] + s["nonbuyout_qty"] + s["return_qty"]
        buyout = (s["delivered_qty"] / attempted * 100) if attempted else None
        if s["delivered_qty"] > 0:
            total_cost += cost_total
            if not cost:
                no_cost += 1
        items_out.append({
            **{k: (round(v, 2) if isinstance(v, float) else v) for k, v in s.items()},
            "cost": cost, "cost_total": round(cost_total, 2),
            "profit": round(profit, 2),
            "profit_unit": round(profit / s["delivered_qty"], 2) if s["delivered_qty"] else None,
            "buyout": round(buyout, 1) if buyout is not None else None,
            "flag": ("loss" if (profit < 0 or (cost and profit <= 0 and s["delivered_qty"] > 0))
                     else ("nocost" if (not cost and s["delivered_qty"] > 0) else "ok")),
        })
    items_out.sort(key=lambda x: x["profit"], reverse=True)

    ordered_rev = tot["delivered_rev"] + tot["nonbuyout_rev"] + tot["return_rev"]
    ordered_qty = tot["delivered_qty"] + tot["nonbuyout_qty"] + tot["return_qty"] + tot["cancel_qty"] + tot["transit_qty"]
    income = tot["delivered_rev"] - total_services
    summary = {
        **{k: (round(v, 2) if isinstance(v, float) else v) for k, v in tot.items()},
        "orders": len(orows),
        "ordered_rev": round(ordered_rev, 2), "ordered_qty": ordered_qty,
        "services_total": round(total_services, 2),
        "services_pct": round(total_services / tot["delivered_rev"] * 100, 1) if tot["delivered_rev"] else None,
        "income": round(income, 2),
        "cost_total": round(total_cost, 2),
        "profit": round(income - total_cost, 2),
        "no_cost_skus": no_cost,
        "buyout_rate": round(tot["delivered_qty"] /
                             (tot["delivered_qty"] + tot["nonbuyout_qty"] + tot["return_qty"]) * 100, 1)
                       if (tot["delivered_qty"] + tot["nonbuyout_qty"] + tot["return_qty"]) else None,
    }
    services = sorted([{"name": k, "sum": round(v, 2)} for k, v in svc_totals.items()],
                      key=lambda x: -x["sum"])
    return {"months": months, "month": ("all" if sel_all else month),
            "summary": summary, "services": services, "items": items_out}

@app.get("/api/yandex/money")
def yandex_money(month: Optional[str] = None):
    """Реальные деньги по датам платёжных поручений (возвраты в данных отрицательные)."""
    conn = get_db()
    months = [r[0] for r in conn.execute(
        "SELECT DISTINCT substr(pp_date,1,7) m FROM ym_money ORDER BY m DESC").fetchall()]
    if not months:
        conn.close()
        return {"months": [], "month": None, "money": None}
    sel_all = (month == "all")
    if not sel_all and (not month or month not in months):
        month = months[0]
    if sel_all:
        rows = conn.execute("SELECT kind, SUM(amount) s FROM ym_money GROUP BY kind").fetchall()
        svc = conn.execute("SELECT SUM(services) s FROM ym_orders").fetchone()["s"] or 0
    else:
        rows = conn.execute(
            "SELECT kind, SUM(amount) s FROM ym_money WHERE substr(pp_date,1,7)=? GROUP BY kind",
            (month,)).fetchall()
        svc = conn.execute(
            "SELECT SUM(services) s FROM ym_orders WHERE substr(date,1,7)=?", (month,)).fetchone()["s"] or 0
    conn.close()
    k = {r["kind"]: round(r["s"], 2) for r in rows}
    payments = k.get("payment", 0)
    comps = k.get("comp_market", 0) + k.get("comp_sber", 0) + k.get("comp_plus", 0)
    refunds = k.get("refund", 0) + k.get("refund_market", 0) + k.get("refund_sber", 0) + k.get("refund_plus", 0)
    withheld = k.get("withheld", 0)
    gross = payments + comps + refunds + withheld  # возвраты/удержания отрицательные в данных
    return {"months": months, "month": ("all" if sel_all else month),
            "money": {"payments": payments, "compensations": round(comps, 2),
                      "refunds": round(refunds, 2), "withheld": round(withheld, 2),
                      "gross": round(gross, 2),
                      "services_hint": round(svc, 2),
                      "net_estimate": round(gross - svc, 2)}}

# ─── Скидки (ручные, общие для всех устройств) ────────────────────────────────
def _init_discounts():
    conn = get_db()
    conn.execute("""CREATE TABLE IF NOT EXISTS sku_discounts (
        sku_base TEXT PRIMARY KEY,
        discount REAL NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL)""")
    # Скидки владельца для распродажи (28.12.2026). Отдельно от sku_discounts:
    # кнопка «Дефолтные скидки» их не трогает. 0 = «без скидки», нет строки = по дефолту.
    conn.execute("""CREATE TABLE IF NOT EXISTS sku_sale_discounts (
        sku_base TEXT PRIMARY KEY,
        discount REAL NOT NULL,
        updated_at TEXT NOT NULL)""")
    conn.commit(); conn.close()
_init_discounts()

@app.get("/api/sale-discounts")
def get_sale_discounts():
    conn = get_db()
    rows = conn.execute("SELECT sku_base, discount FROM sku_sale_discounts").fetchall()
    conn.close()
    return {r["sku_base"]: r["discount"] for r in rows}

@app.post("/api/sale-discounts")
async def set_sale_discount(data: dict):
    base = str(data.get("sku_base") or "").strip()
    val = data.get("discount", None)
    if not base:
        raise HTTPException(status_code=400, detail="нет названия позиции")
    if val is not None and val != "":
        try:
            val = float(val)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="скидка должна быть числом")
        if not 0 <= val <= 99:
            raise HTTPException(status_code=400, detail="скидка от 0 до 99")
    conn = get_db()
    try:
        if val is None or val == "":
            conn.execute("DELETE FROM sku_sale_discounts WHERE sku_base=?", (base,))
        else:
            conn.execute("INSERT OR REPLACE INTO sku_sale_discounts (sku_base, discount, updated_at) VALUES (?,?,?)",
                         (base, val, datetime.now().isoformat()))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}

@app.get("/api/discounts")
def get_discounts():
    conn = get_db()
    rows = conn.execute("SELECT sku_base, discount FROM sku_discounts").fetchall()
    conn.close()
    return {r["sku_base"]: r["discount"] for r in rows}

@app.post("/api/discounts")
async def set_discount(data: dict):
    conn = get_db()
    base = data["sku_base"]
    val = data.get("discount", None)
    if val is None or val == "" or float(val) <= 0:
        conn.execute("DELETE FROM sku_discounts WHERE sku_base=?", (base,))
    else:
        conn.execute("INSERT OR REPLACE INTO sku_discounts (sku_base, discount, updated_at) VALUES (?,?,?)",
                     (base, float(val), datetime.now().isoformat()))
    conn.commit(); conn.close()
    return {"ok": True}

@app.post("/api/discounts/bulk")
async def set_discounts_bulk(data: dict):
    """Полная замена всех скидок (кнопка «Дефолтные скидки»)."""
    discounts = data.get("discounts", {})
    conn = get_db()
    conn.execute("DELETE FROM sku_discounts")
    now = datetime.now().isoformat()
    conn.executemany(
        "INSERT OR REPLACE INTO sku_discounts (sku_base, discount, updated_at) VALUES (?,?,?)",
        [(k, float(v), now) for k, v in discounts.items() if v and float(v) > 0])
    conn.commit(); conn.close()
    return {"ok": True, "count": len(discounts)}

@app.get("/yandex")
def serve_yandex():
    if os.path.exists("yandex.html"):
        return FileResponse("yandex.html", media_type="text/html")
    return FileResponse("index.html", media_type="text/html")



# ═══════════ АВТОСИНК ИЗ POSTGRESQL (LensSklad) + ОСТАТКИ ПО СКЛАДАМ ═══════════
SYNC_ENABLED = os.environ.get("SYNC_ENABLED", "0") == "1"
STORE_FILTERS = [s.strip().lower() for s in os.environ.get(
    "STORES", "мясницк,горохов,интернет").split(",") if s.strip()]

_bystore_cache = {"t": 0, "data": None}

def _store_key(name: str):
    nl = str(name).lower()
    if "мясницк" in nl: return "мясницкая"
    if "горохов" in nl: return "гороховая"
    if "интернет" in nl: return "интернет"
    return nl

def _seen_map():
    """Последняя дата, когда позиция была >0 на складе:
    из снапшотов Перемещений + ежедневной таблицы stock_bystore."""
    import json as _j
    seen = {}
    conn = get_db()
    try:
        for rd, wjs, djs in conn.execute(
                "SELECT report_date, warehouses, data FROM transfers_snapshots"):
            try:
                data = _j.loads(djs)
            except Exception:
                continue
            for wh, items in (data or {}).items():
                wk = _store_key(wh)
                for sku, q in (items or {}).items():
                    if q and q > 0:
                        k = (sku, wk)
                        if rd > seen.get(k, ""):
                            seen[k] = rd
        try:
            for sku, st, d in conn.execute(
                    "SELECT sku_name, store, MAX(date) FROM stock_bystore "
                    "WHERE qty > 0 GROUP BY sku_name, store"):
                k = (sku, _store_key(st))
                if d and d > seen.get(k, ""):
                    seen[k] = d
        except Exception:
            pass  # таблицы может ещё не быть
    finally:
        conn.close()
    return seen

@app.get("/api/sync-inspect")
def sync_inspect(request: _Req, samples: int = 0):
    """Таблицы len* и колонки в PG — для выверки схемы. ?samples=1 — примеры связок."""
    _check_db_key(request)  # аудит 18.08: отдавал схему и сэмплы строк PG анонимно
    import sync
    try:
        out = sync.inspect_schema()
        if samples:
            pg = sync.get_pg()
            cur = pg.cursor()
            smp = {}
            cur.execute("SELECT id, position_id, assortment_id, quantity FROM lendemand_position LIMIT 3")
            smp["lendemand_position"] = [list(map(str, r)) for r in cur.fetchall()]
            cur.execute("SELECT id, moment, name FROM lendemand ORDER BY moment DESC LIMIT 3")
            smp["lendemand_fresh"] = [list(map(str, r)) for r in cur.fetchall()]
            cur.execute("""SELECT COUNT(*) FROM lendemand_position p
                           JOIN lendemand h ON h.id = p.id""")
            smp["join_id_matches"] = cur.fetchone()[0]
            cur.execute("""SELECT COUNT(*) FROM lendemand_position p
                           JOIN lendemand h ON h.id = p.position_id""")
            smp["join_positionid_matches"] = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM lendemand_position")
            smp["positions_total"] = cur.fetchone()[0]
            cur.execute("SELECT MAX(moment) FROM lendemand")
            smp["lendemand_max_moment"] = str(cur.fetchone()[0])
            cur.execute("SELECT MAX(moment) FROM lenretaildemand")
            smp["lenretaildemand_max_moment"] = str(cur.fetchone()[0])
            # Диагностика розницы: чеки в зеркале свежие, но попадают ли их
            # ПОЗИЦИИ в выборку синка? Проверяем обе возможные связки.
            cur.execute("""SELECT COUNT(*) FROM lenretaildemand_position p
                           JOIN lenretaildemand h ON h.id = p.id""")
            smp["retail_join_id_matches"] = cur.fetchone()[0]
            cur.execute("""SELECT COUNT(*) FROM lenretaildemand_position p
                           JOIN lenretaildemand h ON h.id = p.position_id""")
            smp["retail_join_positionid_matches"] = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM lenretaildemand_position")
            smp["retail_positions_total"] = cur.fetchone()[0]
            cur.execute("""SELECT MAX(h.moment) FROM lenretaildemand_position p
                           JOIN lenretaildemand h ON h.id = p.id""")
            smp["retail_join_id_freshest"] = str(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM lenretaildemand WHERE moment >= '2026-01-01'")
            smp["retail_docs_2026"] = cur.fetchone()[0]
            # Формат связки: сэмплы значений + пробные JOIN с обрезкой до uuid
            cur.execute("SELECT id, position_id, assortment_id, quantity FROM lenretaildemand_position LIMIT 3")
            smp["retail_pos_sample"] = [list(map(str, r)) for r in cur.fetchall()]
            cur.execute("SELECT id FROM lenretaildemand ORDER BY moment DESC LIMIT 3")
            smp["retail_doc_id_sample"] = [str(r[0]) for r in cur.fetchall()]
            cur.execute("""SELECT COUNT(*) FROM lenretaildemand_position p
                           JOIN lenretaildemand h ON h.id = RIGHT(p.id, 36)""")
            smp["retail_join_right_id"] = cur.fetchone()[0]
            cur.execute("""SELECT COUNT(*) FROM lenretaildemand_position p
                           JOIN lenretaildemand h ON h.id = RIGHT(p.position_id, 36)""")
            smp["retail_join_right_positionid"] = cur.fetchone()[0]
            cur.execute("""SELECT COUNT(*) FROM lenretaildemand_position p
                           JOIN lenretaildemand h ON RIGHT(h.id, 36) = RIGHT(p.id, 36)""")
            smp["retail_join_right_both"] = cur.fetchone()[0]
            pg.close()
            out["samples"] = smp
        return out
    except Exception as e:
        return {"error": str(e)}

@app.get("/api/sync-verify")
def sync_verify(request: _Req):
    _check_db_key(request)  # аудит 18.08
    import sync
    try:
        return sync.verify_names()
    except Exception as e:
        return {"error": str(e)}

@app.post("/api/sync-now")
def sync_now(request: _Req, dry: int = 0, days: int = 0):
    """Ручной запуск синка. days — ширина окна продаж (для разового бэкфилла), максимум 60."""
    _check_db_key(request)  # аудит 18.08: аноним мог запускать тяжёлый бэкфилл с перезаписью БД
    import sync
    return sync.sync_all(dry=bool(dry), days_back=min(max(int(days), 0), 60))

@app.get("/api/stocks-bystore-debug")
def stocks_bystore_debug(request: _Req):
    """Отладка матчинга имён: сырые имена PG vs канонические имена сайта."""
    _check_db_key(request)  # аудит 18.08
    import sync
    data = stocks_bystore()
    if data.get("error"):
        return data
    pg_names = sorted(data.get("skus", {}).keys())
    conn = get_db()
    site = sorted({_canon_name(r[0]) for r in conn.execute(
        "SELECT DISTINCT sku_name FROM stock_snapshots")})
    conn.close()
    pg_set, site_set = set(pg_names), set(site)
    return {
        "pg_total": len(pg_set), "site_total": len(site_set),
        "matched": len(pg_set & site_set),
        "only_in_pg": sorted(pg_set - site_set)[:40],
        "only_on_site": sorted(site_set - pg_set)[:40],
    }

@app.get("/api/stocks-bystore")
def stocks_bystore():
    """Остатки по трём нужным складам из PG (LensSklad). Кэш 5 минут.
    Возвращает {"stores": [имена], "skus": {base: {"per_store": [q1,q2,q3], "total": t}}}"""
    import time
    if _bystore_cache["data"] is not None and time.time() - _bystore_cache["t"] < 300:
        return _bystore_cache["data"]
    if not os.environ.get("PG_URL"):
        return {"error": "PG_URL не настроен", "stores": [], "skus": {}}
    try:
        import sync
        pg = sync.get_pg()
        cur = pg.cursor()
        cur.execute("""SELECT column_name FROM information_schema.columns
                       WHERE table_schema='public' AND table_name='lenreport_stock_bystore'""")
        cols = [r[0] for r in cur.fetchall()]
        def pick(cands):
            for c in cands:
                if c in cols: return c
            return None
        name_c = pick(["name", "assortment_name", "product_name", "assortment"])
        store_c = pick(["store_name", "storename"])
        qty_c  = pick(["stock", "quantity", "balance", "qty"])
        if not (name_c and qty_c):
            pg.close()
            return {"error": f"Не нашёл колонки, есть: {cols}", "stores": [], "skus": {}}
        if "store_id" in cols and "product_id" in cols:
            # name в отчёте — имя склада; товар лежит в product_id.
            # product_id может ссылаться на lenvariant (модификация) или lenproduct —
            # берём имя модификации в приоритете, иначе имя товара,
            # иначе имя из самого отчёта (если это не название склада)
            # r.id = id ассортимента (модификации/товара), r.product_id = родительский товар
            cur.execute(f"""SELECT COALESCE(v.name, p.name, pp.name) AS sku,
                               st.name AS store,
                               SUM(COALESCE(r.{qty_c},0))
                        FROM lenreport_stock_bystore r
                        JOIN lenstore st ON st.id = r.store_id
                        LEFT JOIN lenvariant v ON v.id = r.id
                        LEFT JOIN lenproduct p ON p.id = r.id
                        LEFT JOIN lenproduct pp ON pp.id = r.product_id
                        WHERE COALESCE(v.name, p.name, pp.name) IS NOT NULL
                        GROUP BY 1, 2""")
        elif store_c:
            cur.execute(f"SELECT {name_c}, {store_c}, SUM(COALESCE({qty_c},0)) "
                        f"FROM lenreport_stock_bystore GROUP BY 1, 2")
        else:
            pg.close()
            return {"error": f"Нет колонки склада, есть: {cols}", "stores": [], "skus": {}}
        rows = cur.fetchall()
        # какие склады попали под фильтр
        stores = sorted({str(r[1]) for r in rows
                         if r[1] and any(f in str(r[1]).lower() for f in STORE_FILTERS)})
        skus = {}
        for name, store, q in rows:
            if not name or not store: continue
            st = str(store)
            if st not in stores: continue
            full = str(name)
            base = _canon_name(full)
            m = _re.search(r"\(([^)]+)\)\s*$", full)
            size = m.group(1) if m else ""
            rec = skus.setdefault(base, {"per_store": [0.0] * len(stores),
                                         "total": 0.0, "sizes": {}})
            i = stores.index(st)
            qty = float(q or 0)
            rec["per_store"][i] += qty
            rec["total"] += qty
            srec = rec["sizes"].setdefault(size, {"full": full,
                                                  "per": [0.0] * len(stores),
                                                  "last": [None] * len(stores),
                                                  "seen": [None] * len(stores)})
            srec["per"][i] += qty
        # последняя продажа каждой позиции на каждом складе (отгрузки + розница)
        try:
            cur.execute("""
                SELECT sku, store, MAX(last)::date FROM (
                    SELECT COALESCE(v.name, p.name) AS sku, st.name AS store,
                           MAX(h.moment) AS last
                    FROM lendemand_position dp
                    JOIN lendemand h ON h.id = dp.id
                    JOIN lenstore st ON st.id = h.store_id
                    LEFT JOIN lenvariant v ON v.id = RIGHT(dp.assortment_id, 36)
                    LEFT JOIN lenproduct p ON p.id = RIGHT(dp.assortment_id, 36)
                    WHERE COALESCE(v.name, p.name) IS NOT NULL
                    GROUP BY 1, 2
                    UNION ALL
                    SELECT COALESCE(v.name, p.name), st.name, MAX(h.moment)
                    FROM lenretaildemand_position rp
                    JOIN lenretaildemand h ON h.id = rp.id
                    JOIN lenstore st ON st.id = h.store_id
                    LEFT JOIN lenvariant v ON v.id = RIGHT(rp.assortment_id, 36)
                    LEFT JOIN lenproduct p ON p.id = RIGHT(rp.assortment_id, 36)
                    WHERE COALESCE(v.name, p.name) IS NOT NULL
                    GROUP BY 1, 2
                ) t GROUP BY 1, 2
            """)
            last_map = {}
            for skuname, storename, last in cur.fetchall():
                if skuname and storename and last:
                    last_map[(str(skuname), str(storename))] = str(last)
            seen = _seen_map()
            for base, rec in skus.items():
                for size, srec in rec["sizes"].items():
                    for i, st in enumerate(stores):
                        srec["last"][i] = last_map.get((srec["full"], st))
                        srec["seen"][i] = seen.get((srec["full"], _store_key(st)))
        except Exception:
            pass  # хронология не критична для отдачи остатков
        pg.close()
        data = {"stores": stores, "skus": skus}
        _bystore_cache["t"] = time.time()
        _bystore_cache["data"] = data
        return data
    except Exception as e:
        return {"error": str(e), "stores": [], "skus": {}}

if SYNC_ENABLED:
    from apscheduler.schedulers.background import BackgroundScheduler
    _sync_sched = BackgroundScheduler(timezone="Europe/Moscow")
    _sync_sched.add_job(lambda: __import__("sync").sync_all(), "cron", hour=6, minute=0)
    # Самопочинка (27.12.2026): дни без продаж, пропущенные остатки, раз в неделю
    # 30 дней продаж заново. Если чинить нечего, это несколько быстрых запросов к SQLite.
    _sync_sched.add_job(lambda: __import__("sales_docs").maintain("schedule"),
                        "cron", hour="0,3,7,10,13,16,19,22", minute=20)
    _sync_sched.start()

# --- read-only Postgres mirror access (len* tables) ---
import os as _os
import re as _re_db
_SQL_OK = _re_db.compile(r'^\s*(?:select|with)\b', _re_db.IGNORECASE)
_SQL_BAD = _re_db.compile(r'\b(?:insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|vacuum|reindex|refresh)\b', _re_db.IGNORECASE)

def _pg_ro_conn():
    import psycopg2
    conn = psycopg2.connect(_os.environ["PG_URL"], connect_timeout=10)
    conn.set_session(readonly=True, autocommit=True)
    return conn

def _check_db_key(request: _Req):
    # Fail-closed: раньше при НЕзаданном DB_QUERY_KEY проверка молча отключалась,
    # и /api/db/query становился публичным доступом ко всему PG-зеркалу.
    key = _os.environ.get("DB_QUERY_KEY")
    if not key:
        raise HTTPException(status_code=503, detail="DB_QUERY_KEY is not configured")
    import hmac as _hmac
    if not _hmac.compare_digest(request.headers.get("X-DB-Key") or "", key):
        raise HTTPException(status_code=401, detail="bad or missing X-DB-Key")

@app.get("/api/db/tables")
def db_tables(request: _Req):
    _check_db_key(request)
    conn = _pg_ro_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT t.table_name, COALESCE(s.n_live_tup,0) FROM information_schema.tables t LEFT JOIN pg_stat_user_tables s ON s.relname=t.table_name WHERE t.table_schema='public' ORDER BY t.table_name")
            rows = [{"table": r[0], "approx_rows": int(r[1])} for r in cur.fetchall()]
    finally:
        conn.close()
    return {"count": len(rows), "tables": rows}

@app.get("/api/db/columns")
def db_columns(table: str, request: _Req):
    _check_db_key(request)
    conn = _pg_ro_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (table,))
            cols = [{"name": r[0], "type": r[1]} for r in cur.fetchall()]
    finally:
        conn.close()
    if not cols:
        raise HTTPException(status_code=404, detail="table not found")
    return {"table": table, "columns": cols}

@app.post("/api/db/query")
async def db_query(payload: dict, request: _Req):
    _check_db_key(request)
    sql = (payload or {}).get("sql", "").strip().rstrip(";").strip()
    try:
        limit = int((payload or {}).get("limit", 1000))
    except Exception:
        limit = 1000
    limit = max(1, min(limit, 50000))
    if not sql:
        raise HTTPException(status_code=400, detail="empty sql")
    if ";" in sql:
        raise HTTPException(status_code=400, detail="single statement only")
    if not _SQL_OK.match(sql):
        raise HTTPException(status_code=400, detail="only SELECT / WITH allowed")
    if _SQL_BAD.search(sql):
        raise HTTPException(status_code=400, detail="read-only endpoint")
    wrapped = "SELECT * FROM (" + sql + ") AS _q LIMIT " + str(limit)
    conn = _pg_ro_conn()
    try:
        with conn.cursor() as cur:
            # Ограничение стоимости запроса: без таймаута один pg_sleep/cross join
            # держал поток единственного воркера и соединение PG до 10 минут.
            cur.execute("SET statement_timeout = '15s'")
            cur.execute(wrapped)
            cols = [d[0] for d in cur.description]
            data = [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        raise HTTPException(status_code=400, detail="query error: " + str(e))
    finally:
        conn.close()
    return {"columns": cols, "row_count": len(data), "rows": data}


@app.get("/{full_path:path}")
def serve_frontend(full_path: str):
    if os.path.exists("index.html"):
        return FileResponse("index.html", media_type="text/html")
    return {"error": "not found"}

# --- rebuild_history: точная история остатков из МойСклад API (роуты вставляются в начало) ---
try: import rebuild_history as _rbh; _rbh.attach(app)
except Exception as _e: print("rebuild_history attach failed:", _e)
    

# --- sales_docs: цены и продажи напрямую из МойСклада, самопочинка дыр (27.12.2026) ---
try:
    import sales_docs as _sdocs
    _sdocs.attach(app)
    if SYNC_ENABLED: _sdocs.start_background()
except Exception as _e: print("sales_docs attach failed:", _e)

# --- paris: остатки Shopify (Париж) + подсортировка ---
try: import paris as _prs; _prs.attach(app)
except Exception as _e: print("paris attach failed:", _e)
    
