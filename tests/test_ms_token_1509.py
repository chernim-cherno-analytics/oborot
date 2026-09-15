"""Инцидент 15.09.2026: отвергнутый MS_TOKEN должен давать понятный 502 с текстом,
а не голый 500; sync_all не должен останавливаться на упавших остатках."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.makedirs("/data", exist_ok=True)
os.environ.setdefault("MS_TOKEN", "test-token")
import httpx
from fastapi import HTTPException
import rebuild_history as rh


class _R:
    def __init__(self, code, text="", payload=None):
        self.status_code, self.text, self._p = code, text, payload or {}
    def json(self): return self._p


def test_401_is_502_with_message():
    saved = httpx.get
    notes = []
    import sync
    saved_notify = sync._notify
    sync._notify = lambda t, dry: notes.append(t)
    httpx.get = lambda url, params=None, headers=None, timeout=None: _R(401, '{"errors":[{"error":"Неверный токен"}]}')
    try:
        rh._sod_cache.clear()
        try:
            rh.stock_on_date("2026-09-15")
            assert False, "ожидался HTTPException"
        except HTTPException as e:
            assert e.status_code == 502, e.status_code
            assert "MS_TOKEN отвергнут" in e.detail["error"], e.detail
            assert e.detail["ms_status"] == 401
        assert rh.ms_status()["status"] == 401
        assert notes and "MS_TOKEN" in notes[0], notes
        # повторный отказ в течение часа — без второго алерта
        try: rh.stock_on_date("2026-09-14")
        except HTTPException: pass
        assert len(notes) == 1, notes
    finally:
        httpx.get = saved
        sync._notify = saved_notify
        rh._ms_auth_state.update(rejected_at=None, status=None, alerted_at=0.0)


def test_sync_all_continues_when_stock_fails():
    import sync
    notes = []
    saved = (sync.sync_stock, sync.sync_sales, sync._notify)
    sync.sync_stock = lambda dry=False: (_ for _ in ()).throw(RuntimeError("MS_TOKEN отвергнут"))
    sync.sync_sales = lambda dry=False, days_back=3: {"sales_rows": 5, "sales_days": ["d"], "retail_rows": 1}
    sync._notify = lambda t, dry: notes.append(t)
    try:
        out = sync.sync_all(dry=True)
        assert out["stock"]["error"].startswith("MS_TOKEN"), out
        assert out["sales"]["sales_rows"] == 5, "продажи не выполнились после падения остатков"
        assert out["ok"] is False and "sync_stock" in out["error"], out
    finally:
        sync.sync_stock, sync.sync_sales, sync._notify = saved


if __name__ == "__main__":
    for fn in (test_401_is_502_with_message, test_sync_all_continues_when_stock_fails):
        fn(); print("PASS ", fn.__name__)
