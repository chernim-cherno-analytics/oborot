# -*- coding: utf-8 -*-
"""
sales_docs.py: то, что раньше бралось из зеркала LensSklad (Postgres), теперь
читается напрямую из МойСклада, плюс самопочинка дыр в данных (27.12.2026).

Зачем (проверка 27.12.2026, claude/AUDIT_tablica_2026-12-27.md):
  * зеркало не отвечало с 04.12: пропали розничные цены, себестоимость,
    страница «Яндекс» и даты последней продажи по складам;
  * после отказов MS_TOKEN (30.08 - 09.09 и 14 - 19.11) в sales_data остались
    дни без единой продажи: синк брал только 3 последних дня, а пересборка
    истории чинит лишь остатки. Дни «в стоке» при этом считались, и
    оборачиваемость занижалась.

Формула оборачиваемости здесь НЕ меняется, чинятся только входные данные.

Таблицы:
  sales_detail(date, sku_name, doc_type, store, agent, qty, revenue):
      те же продажи и возвраты, но со складом и контрагентом. Нужна для дат
      последней продажи по складам и страницы «Яндекс». В расчёт
      оборачиваемости не входит.
  data_meta(key, value): служебные отметки (что уже догружено).
"""
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException

DETAIL_SINCE = "2025-01-01"      # глубже продаж в sales_data нет
GAP_LOOKBACK_DAYS = 180          # за сколько дней ищем дыры
WIDE_DAYS = 30                   # раз в неделю перечитываем столько дней продаж
CHUNK_DAYS = 10                  # одна порция догрузки
REPAIR_KEY = "repair_2026_12_27"
REPAIR_FROM = "2026-08-26"       # за 4 дня до первой дыры

DAILY_GRID_DAYS = 740            # окно оборачиваемости (2 года) с запасом: остатки за каждый день

PRICES_PATH = "/data/ms_prices.json"

_maint_lock = threading.Lock()
state = {"running": False, "phase": "idle", "error": None,
         "started": None, "finished": None, "log": []}


def _msk_today() -> date:
    return datetime.now(timezone(timedelta(hours=3))).date()


def _log(msg: str):
    line = datetime.now().isoformat(timespec="seconds") + " " + msg
    print("maintenance:", msg)
    state["log"] = (state["log"] + [line])[-40:]


# ── служебные таблицы ────────────────────────────────────────────────────────

def ensure_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS sales_detail (
        date TEXT NOT NULL, sku_name TEXT NOT NULL, doc_type TEXT NOT NULL,
        store TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '',
        qty REAL NOT NULL DEFAULT 0, revenue REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (date, sku_name, doc_type, store, agent))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sd_agent ON sales_detail(agent, date)")
    conn.execute("CREATE TABLE IF NOT EXISTS data_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


def meta_get(key, default=None):
    import sync
    conn = sync.get_sqlite()
    try:
        ensure_tables(conn)
        row = conn.execute("SELECT value FROM data_meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default
    finally:
        conn.close()


def meta_set(key, value):
    import sync
    conn = sync.get_sqlite()
    try:
        ensure_tables(conn)
        conn.execute("INSERT OR REPLACE INTO data_meta (key, value) VALUES (?, ?)",
                     (key, json.dumps(value, ensure_ascii=False)))
        conn.commit()
    finally:
        conn.close()


def write_detail(conn, d_from, d_to, sales, returns):
    """Перезаписывает sales_detail за окно. returns=None: возвраты не трогаем.
    Строки: (date, sku, qty, revenue, store, agent)."""
    ensure_tables(conn)
    for kind, rows in (("sale", sales), ("return", returns)):
        if rows is None:
            continue
        agg = {}
        for row in rows:
            d, sku, q, r = row[:4]
            store, agent = (row[4], row[5]) if len(row) > 5 else ("", "")
            if not (d_from <= d <= d_to):
                continue
            cur = agg.setdefault((d, sku, store or "", agent or ""), [0.0, 0.0])
            cur[0] += q
            cur[1] += r
        conn.execute("DELETE FROM sales_detail WHERE date>=? AND date<=? AND doc_type=?",
                     (d_from, d_to, kind))
        conn.executemany(
            "INSERT OR REPLACE INTO sales_detail (date, sku_name, doc_type, store, agent, qty, revenue) "
            "VALUES (?,?,?,?,?,?,?)",
            [(d, s, kind, st, ag, v[0], v[1]) for (d, s, st, ag), v in agg.items()])


# ── поиск и заделка дыр ──────────────────────────────────────────────────────

def sales_gaps(lookback=GAP_LOOKBACK_DAYS):
    """Дни без единой строки продаж (кроме подтверждённо пустых), до вчера включительно.
    До утреннего синка (06:00 МСК) вчерашний день ещё не дочитан, его не считаем."""
    import sync
    synced = datetime.now(timezone(timedelta(hours=3))).hour >= 7
    end = _msk_today() - timedelta(days=1 if synced else 2)
    start = end - timedelta(days=lookback)
    conn = sync.get_sqlite()
    try:
        have = {r[0] for r in conn.execute(
            "SELECT DISTINCT date FROM sales_data WHERE date>=? AND doc_type='sale'",
            (start.isoformat(),))}
        first = conn.execute("SELECT MIN(date) FROM sales_data").fetchone()[0]
    finally:
        conn.close()
    if not first:
        return []
    empty = set(meta_get("confirmed_empty_sales", []))
    out, d = [], max(start, date.fromisoformat(first))
    while d <= end:
        k = d.isoformat()
        if k not in have and k not in empty:
            out.append(k)
        d += timedelta(days=1)
    return out


def stock_gaps(lookback=GAP_LOOKBACK_DAYS):
    """Пропущенные даты остатков, до вчера включительно."""
    import sync
    end = _msk_today() - timedelta(days=1)
    start = end - timedelta(days=lookback)
    conn = sync.get_sqlite()
    try:
        have = {r[0] for r in conn.execute(
            "SELECT DISTINCT date FROM stock_snapshots WHERE date>=?", (start.isoformat(),))}
    finally:
        conn.close()
    if not have:
        return []
    out, d = [], date.fromisoformat(min(have))
    while d <= end:
        if d.isoformat() not in have:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _blocks(days):
    """Соседние дни собираем в отрезки [(с, по)]."""
    out = []
    for k in days:
        d = date.fromisoformat(k)
        if out and (d - out[-1][1]).days <= 1:
            out[-1][1] = d
        else:
            out.append([d, d])
    return [(a, b) for a, b in out]


def _chunks(a: date, b: date, step=CHUNK_DAYS):
    while a <= b:
        e = min(a + timedelta(days=step - 1), b)
        yield a, e
        a = e + timedelta(days=1)


def reload_sales(a: date, b: date):
    """Перечитать продажи и возвраты за период, порциями. Каждая порция атомарна."""
    import sync
    rep = []
    for x, y in _chunks(a, b):
        r = sync.sync_sales(d_from=x.isoformat(), d_to=y.isoformat(), allow_empty=True)
        rep.append({"from": x.isoformat(), "to": y.isoformat(),
                    "net_before": r.get("net_before"), "net_after": r.get("net_after")})
        _log(f"продажи {x} - {y}: было {r.get('net_before')}, стало {r.get('net_after')}")
        if r.get("returns_error"):
            raise RuntimeError("возвраты не прочитаны: " + r["returns_error"])
    return rep


def fill_stock_day(d: str) -> int:
    """Записать остатки за пропущенный день. Существующие строки не трогаем.
    Ноль пишем, только если товар пропал и на следующей дате его тоже нет:
    переименованная карточка не должна получить ложное «распродано»."""
    import sync
    import rebuild_history as rh
    totals = rh._ms_stock_on(d)
    if len(totals) < sync.MIN_STOCK_ROWS:
        raise RuntimeError(f"остатки за {d} подозрительно пусты")
    conn = sync.get_sqlite()
    try:
        pd = conn.execute("SELECT MAX(date) FROM stock_snapshots WHERE date<?", (d,)).fetchone()[0]
        nd = conn.execute("SELECT MIN(date) FROM stock_snapshots WHERE date>?", (d,)).fetchone()[0]
        pos = lambda x: {r[0] for r in conn.execute(
            "SELECT sku_name FROM stock_snapshots WHERE date=? AND stock_qty>0", (x,))} if x else set()
        before, after = pos(pd), pos(nd)
        gone = before - set(totals) - after
        if nd:
            # МойСклад отдаёт прошлые остатки под СЕГОДНЯШНИМ именем карточки.
            # Имя, которого нет ни на дату до, ни на дату после, это позже
            # переименованный товар: его продажи тех дней лежат под старым именем,
            # и новое имя получило бы дни «в стоке» без выручки. Не пишем.
            totals = {n: q for n, q in totals.items() if n in before or n in after}
        now = datetime.now().isoformat()
        conn.executemany(
            "INSERT OR IGNORE INTO stock_snapshots (date, sku_name, stock_qty, uploaded_at) VALUES (?,?,?,?)",
            [(d, n, q, now) for n, q in totals.items()] + [(d, n, 0.0, now) for n in gone])
        conn.commit()
    finally:
        conn.close()
    return len(totals)


def backfill_detail():
    """Продажи по складам и контрагентам вглубь до DETAIL_SINCE. Только sales_detail:
    sales_data за старые периоды не переписывается."""
    import sync
    done = meta_get("detail_from")
    if done is None:
        return
    lo = date.fromisoformat(DETAIL_SINCE)
    cur = date.fromisoformat(done)
    while cur > lo:
        a = max(lo, cur - timedelta(days=CHUNK_DAYS))
        b = cur - timedelta(days=1)
        fa, fb = a.isoformat(), b.isoformat()
        sales, returns = sync.fetch_period(fa, fb)
        conn = sync.get_sqlite()
        try:
            write_detail(conn, fa, fb, sales, returns)
            conn.commit()
        finally:
            conn.close()
        meta_set("detail_from", fa)
        state["phase"] = "склады и контрагенты: дошли до " + fa
        cur = a
        time.sleep(0.5)
    _log("история по складам и контрагентам загружена с " + DETAIL_SINCE)


def maintain(trigger="startup"):
    """Самопочинка: дыры в продажах и остатках, недельное широкое окно, история по складам."""
    if not _maint_lock.acquire(blocking=False):
        return {"busy": True}
    state.update(running=True, error=None, phase="start", finished=None,
                 started=datetime.now().isoformat(timespec="seconds"))
    changed = False
    problems = []
    try:
        import sync
        today = _msk_today()

        # 1. Разовая починка осени: дыры 30.08 - 09.09 и 14 - 19.11, обрезанные
        #    дни на их краях и правки документов позже трёхдневного окна.
        if not meta_get(REPAIR_KEY):
            state["phase"] = "продажи с " + REPAIR_FROM
            try:
                backup_sales()
                rep = reload_sales(date.fromisoformat(REPAIR_FROM), today)
                meta_set(REPAIR_KEY, {"at": datetime.now().isoformat(timespec="seconds"), "chunks": rep})
                meta_set("last_wide", today.isoformat())
                if meta_get("detail_from") is None:
                    meta_set("detail_from", REPAIR_FROM)
                changed = True
            except Exception as e:
                problems.append(f"продажи с {REPAIR_FROM}: {e}")

        # 2. Любые другие дни без продаж: перечитываем с запасом (3 дня до, 1 после).
        gaps = sales_gaps()
        if gaps:
            state["phase"] = "дни без продаж"
            for a, b in _blocks(gaps):
                try:
                    reload_sales(a - timedelta(days=3), min(b + timedelta(days=1), today))
                    changed = True
                except Exception as e:
                    problems.append(f"продажи {a} - {b}: {e}")
            if not problems:
                left = sales_gaps()
                if left:   # МойСклад ответил, документов за день действительно нет
                    meta_set("confirmed_empty_sales",
                             sorted(set(meta_get("confirmed_empty_sales", [])) | set(left)))
                    _log("дни без продаж и в МойСкладе: " + ", ".join(left))

        # 3. Пропущенные даты остатков.
        for d in stock_gaps():
            state["phase"] = "остатки за " + d
            try:
                n = fill_stock_day(d)
                _log(f"остатки за {d}: {n} позиций")
                changed = True
            except Exception as e:
                problems.append(f"остатки за {d}: {e}")
                break

        # 3а. Остатки за КАЖДЫЙ день окна оборачиваемости (решение Влада 28.12).
        #     До 20.07.2025 история лежала по понедельникам: выручка бралась за
        #     неделю, а день засчитывался один, и старые позиции завышались.
        #     Существующие даты не трогаем, дописываем только недостающие.
        if not problems:
            todo = stock_gaps(DAILY_GRID_DAYS)
            for n, d in enumerate(todo, 1):
                state["phase"] = f"остатки по дням: {n} из {len(todo)} ({d})"
                try:
                    fill_stock_day(d)
                    changed = True
                except Exception as e:
                    problems.append(f"остатки за {d}: {e}")
                    break
            if todo and not problems:
                _log(f"остатки по дням дописаны: {len(todo)} дат, {todo[0]} - {todo[-1]}")

        # 4. Раз в неделю перечитываем 30 дней: документы правят задним числом.
        lw = meta_get("last_wide")
        if not lw or (today - date.fromisoformat(lw)).days >= 7:
            state["phase"] = f"продажи за {WIDE_DAYS} дней"
            try:
                reload_sales(today - timedelta(days=WIDE_DAYS), today)
                meta_set("last_wide", today.isoformat())
                changed = True
            except Exception as e:
                problems.append(f"продажи за {WIDE_DAYS} дней: {e}")

        if changed:
            state["phase"] = "пересборка таблиц"
            rebuild_caches()

        # 5. История по складам и контрагентам (в расчёт не входит).
        if not problems:
            state["phase"] = "склады и контрагенты"
            backfill_detail()
            drop_caches()
        state["phase"] = "done"
    except Exception as e:
        problems.append(str(e))
    finally:
        if problems:
            state["error"] = "; ".join(p[:300] for p in problems)
            state["phase"] = "failed"
            _log("ошибка: " + state["error"])
            try:
                import sync
                if time.time() - state.get("alerted_at", 0) > 20 * 3600:   # не чаще раза в сутки
                    state["alerted_at"] = time.time()
                    sync._notify("⚠️ Догрузка данных не прошла: " + state["error"][:600], False)
            except Exception:
                pass
        state["running"] = False
        state["finished"] = datetime.now().isoformat(timespec="seconds")
        _maint_lock.release()
    return {"ok": not problems, "problems": problems}


def drop_caches():
    import rebuild_history as rh
    rh._sbm_cache["data"] = None
    rh._ya_cache["data"] = None
    rh._bys_cache["data"] = None
    try:
        import paris
        paris._SBS_CACHE.clear()
    except Exception:
        pass


def rebuild_caches():
    import main as site
    conn = site.get_db()
    try:
        site.rebuild_analytics_json(conn)
    finally:
        conn.close()
    drop_caches()


def start_background(delay=45):
    def _run():
        time.sleep(delay)
        maintain("startup")
    threading.Thread(target=_run, daemon=True).start()


# ── копия продаж перед разовой починкой ──────────────────────────────────────

def backup_sales():
    """Копия sales_data. Повторный запуск уже сделанную копию не перезаписывает."""
    import sync
    conn = sync.get_sqlite()
    try:
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name='sales_data_backup'").fetchone()
        if not has:
            conn.execute("CREATE TABLE sales_data_backup AS SELECT * FROM sales_data")
            conn.commit()
            _log("сделана копия продаж (sales_data_backup)")
    finally:
        conn.close()


def restore_sales():
    """Вернуть продажи из копии (POST /api/sales-restore, по ключу)."""
    import sync
    with sync.sales_lock:
        conn = sync.get_sqlite()
        try:
            n = conn.execute("SELECT COUNT(*) FROM sales_data_backup").fetchone()[0]
            if not n:
                raise RuntimeError("копия пуста")
            cols = "date, sku_name, qty, revenue, doc_type"
            conn.execute("DELETE FROM sales_data")
            conn.execute(f"INSERT INTO sales_data ({cols}) SELECT {cols} FROM sales_data_backup")
            conn.commit()
        finally:
            conn.close()
    rebuild_caches()
    return {"restored_rows": n}


# ── цены ─────────────────────────────────────────────────────────────────────

_prices = {"t": 0.0, "data": None, "error": None, "source": None}
_prices_lock = threading.Lock()


def prices():
    """{имя товара: {price, cost, purchase}} из карточек МойСклада. Кэш 1 час.
    Если МойСклад не ответил, отдаём последнюю удачную копию с диска."""
    with _prices_lock:
        if _prices["data"] is not None and time.time() - _prices["t"] < 3600:
            return _prices["data"]
        import rebuild_history as rh
        import main as site
        try:
            out, offset = {}, 0
            while True:
                r = rh._ms_get(f"{rh.MS_API_BASE}/entity/product",
                               params={"filter": "archived=true;archived=false",
                                       "limit": 1000, "offset": offset})
                rows = r.json().get("rows", [])
                for p in rows:
                    n = p.get("name")
                    if not n:
                        continue
                    rec = out.setdefault(str(n), {"purchase": 0.0, "cost": 0.0, "price": 0.0})
                    vals = {"purchase": float((p.get("buyPrice") or {}).get("value") or 0) / 100.0}
                    for sp in p.get("salePrices") or []:
                        t = (sp.get("priceType") or {}).get("name")
                        k = {"Цена продажи": "price", "Себестоимость": "cost"}.get(t)
                        if k:
                            vals[k] = float(sp.get("value") or 0) / 100.0
                    for k, v in vals.items():
                        rec[k] = max(rec[k], v)
                if len(rows) < 1000:
                    break
                offset += 1000
            if not out:
                raise RuntimeError("МойСклад вернул пустой список товаров")
            for n in list(out):   # старое имя товара → каноническое
                c = site._canon_name(n)
                if c not in out:
                    out[c] = out[n]
            _prices.update(t=time.time(), data=out, error=None, source="moysklad")
            try:
                tmp = PRICES_PATH + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(out, f, ensure_ascii=False)
                os.replace(tmp, PRICES_PATH)
            except Exception as e:
                print("prices: копия на диск не записана:", e)
            return out
        except Exception as e:
            _prices["error"] = str(getattr(e, "detail", e))[:300]
            print("prices: МойСклад не ответил:", _prices["error"])
            data = _prices["data"]
            if data is None and os.path.exists(PRICES_PATH):
                with open(PRICES_PATH, encoding="utf-8") as f:
                    data = json.load(f)
            if data is None:
                raise HTTPException(status_code=502, detail="Цены из МойСклада не прочитаны")
            # повтор через 5 минут, а не через час
            _prices.update(t=time.time() - 3300, data=data, source="копия")
            return data


# ── даты последней продажи и «Яндекс» ────────────────────────────────────────

def last_sale_map():
    """{(полное имя, склад): дата последней продажи}."""
    import sync
    conn = sync.get_sqlite()
    try:
        ensure_tables(conn)
        return {(r[0], r[1]): r[2] for r in conn.execute(
            "SELECT sku_name, store, MAX(date) FROM sales_detail "
            "WHERE doc_type='sale' AND store<>'' GROUP BY sku_name, store")}
    finally:
        conn.close()


def yandex_data():
    """Продажи Яндекс Маркета по месяцам, формат прежний."""
    import sync
    import main as site
    import rebuild_history as rh
    conn = sync.get_sqlite()
    try:
        ensure_tables(conn)
        cands = [r[0] for r in conn.execute(
            "SELECT agent, COUNT(*) c FROM sales_detail WHERE agent<>'' AND doc_type='sale' "
            "GROUP BY agent HAVING c>=100 ORDER BY c DESC LIMIT 12")]
        ya, names = None, {}
        for a in cands:
            nm = rh._agent_name(a)
            names[a] = nm
            if "яндекс" in nm.lower() or "yandex" in nm.lower():
                ya = a
                break
        if not ya:
            if state["running"]:
                return {"error": "Продажи загружаются из МойСклада, загляни через несколько минут"}
            return {"error": "Контрагент Яндекса не найден среди массовых контрагентов"}
        skus, rets = {}, {}
        for m, sku, kind, q, r in conn.execute(
                "SELECT substr(date,1,7), sku_name, doc_type, SUM(qty), SUM(revenue) "
                "FROM sales_detail WHERE agent=? GROUP BY 1,2,3", (ya,)):
            tgt = rets if kind == "return" else skus.setdefault(site._canon_name(sku), {})
            cur = tgt.setdefault(m, [0.0, 0.0])
            cur[0] += q or 0
            cur[1] += r or 0
    finally:
        conn.close()
    rnd = lambda d: {m: [round(v[0], 1), round(v[1])] for m, v in d.items()}
    since = meta_get("detail_from") or REPAIR_FROM
    label = names[ya] + " · данные с " + ".".join(reversed(since.split("-")))
    if since > DETAIL_SINCE:
        label += " (история ещё загружается)"
    return {"agent": label, "skus": {b: rnd(d) for b, d in skus.items()}, "returns": rnd(rets)}


# ── состояние данных ─────────────────────────────────────────────────────────

def data_health():
    """GET /api/data-health: свежесть и полнота данных, для плашки на страницах."""
    import sync
    import rebuild_history as rh
    conn = sync.get_sqlite()
    try:
        last_stock = conn.execute("SELECT MAX(date) FROM stock_snapshots").fetchone()[0]
        last_sale = conn.execute("SELECT MAX(date) FROM sales_data WHERE doc_type='sale'").fetchone()[0]
    finally:
        conn.close()
    today = _msk_today()
    age = (today - date.fromisoformat(last_stock)).days if last_stock else None
    warnings = []
    fmt = lambda k: ".".join(reversed(k.split("-")[1:]))
    span = lambda ds: ", ".join(fmt(a.isoformat()) if a == b else f"{fmt(a.isoformat())}-{fmt(b.isoformat())}"
                                for a, b in _blocks(ds))
    if rh._ms_auth_state["rejected_at"]:
        warnings.append("МойСклад не принимает токен, данные не обновляются")
    if age is None or age > 1:
        warnings.append(f"Остатки не обновлялись с {fmt(last_stock) if last_stock else '?'}")
    sg, kg = sales_gaps(), stock_gaps()
    busy = " (догружаются)" if state["running"] else ""
    if sg:
        warnings.append(f"Нет продаж за {span(sg)}{busy}: оборачиваемость занижена")
    if kg:
        warnings.append(f"Нет остатков за {span(kg)}{busy}")
    if _prices["error"]:
        warnings.append("Цены из МойСклада не обновляются, показаны прежние"
                        if _prices["data"] else "Цены из МойСклада не прочитаны")
    return {"warnings": warnings, "last_stock": last_stock, "last_sale": last_sale,
            "sales_gaps": sg, "stock_gaps": kg,
            "confirmed_empty_sales": meta_get("confirmed_empty_sales", []),
            "last_wide": meta_get("last_wide"), "detail_from": meta_get("detail_from"),
            "repair": meta_get(REPAIR_KEY), "prices_source": _prices["source"],
            "prices_error": _prices["error"],
            "telegram_configured": bool(os.environ.get("TG_TOKEN") and os.environ.get("TG_CHAT")),
            "maintenance": {k: state[k] for k in ("running", "phase", "error", "started", "finished")},
            "log": state["log"][-20:]}


HEALTH_JS = """(function(){
  fetch('/api/data-health',{cache:'no-store'}).then(function(r){return r.ok?r.json():null}).then(function(h){
    if(!h||!h.warnings||!h.warnings.length) return;
    var el=document.createElement('div');
    el.id='dataHealth'; el.setAttribute('role','status');
    el.style.cssText='position:fixed;left:16px;bottom:16px;z-index:9999;max-width:460px;padding:10px 34px 10px 14px;border-radius:10px;background:#7a1d1e;color:#fff;font:13px/1.45 Helvetica,Arial,sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.25)';
    h.warnings.forEach(function(t){var p=document.createElement('div');p.textContent=t;el.appendChild(p)});
    var b=document.createElement('button');
    b.textContent='\\u00d7'; b.setAttribute('aria-label','Скрыть');
    b.style.cssText='position:absolute;right:8px;top:6px;background:none;border:0;color:#fff;font-size:18px;cursor:pointer';
    b.onclick=function(){el.remove()}; el.appendChild(b);
    document.body.appendChild(el);
  }).catch(function(){});
})();
"""


def attach(app):
    """Роуты в НАЧАЛО списка, до catch-all /{full_path:path}."""
    from fastapi.responses import Response
    from starlette.requests import Request
    import rebuild_history as rh

    def health_js():
        return Response(HEALTH_JS, media_type="application/javascript; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})

    def sales_restore(request: Request):
        rh._check_key(request)
        return restore_sales()

    n0 = len(app.router.routes)
    app.add_api_route("/api/data-health", data_health, methods=["GET"])
    app.add_api_route("/data-health.js", health_js, methods=["GET"])
    app.add_api_route("/api/sales-restore", sales_restore, methods=["POST"])
    new = app.router.routes[n0:]
    del app.router.routes[n0:]
    app.router.routes[:0] = new
