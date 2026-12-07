"""Полные интеграционные pytest-тесты:
- Real SQLite DatabaseManager (CRUD, duplicate safety, stats, dialogue threads)
- FastAPI Control Panel (all endpoints, live platform switch, calendar, filters)
- Security: WEB_API_TOKEN 401/200 on REST, screenshot ?token=, WebSocket /ws/live policy violation
- Telegram Bot: AdminOnlyMiddleware, /start, /step, /chatstep, /reply, /slots, /book, /backup, callbacks, HTML escaping
"""
import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from ai.bandits import PromptThompsonBandit
from ai.chat_agent import AutonomousChatAgent
from bot.telegram import (
    BOT_COMMANDS,
    AdminOnlyMiddleware,
    cb_draft_regen,
    cb_draft_send,
    cb_draft_skip,
    cb_start,
    cb_stats,
    cb_step,
    cb_stop,
    cb_toggle_dry,
    cb_vchat_send,
    cb_vchat_skip,
    cmd_backup,
    cmd_book,
    cmd_chatstep,
    cmd_reply,
    cmd_slots,
    cmd_start,
    cmd_step,
    register_bot_commands,
    send_dry_run_preview,
    send_match_notification,
)
from config import settings
from core.backup_service import DatabaseBackupService
from core.base_client import CandidateProfile
from core.chat_worker import ChatWorker, PendingDraft
from core.proxy.manager import GeoProxyManager
from core.visual_chat_worker import VisualChatAssistant
from core.worker import SwipeWorker
from database.models import SwipeDecision
from database.repository import DatabaseManager
from filters.engine import ProfileFilterEngine
from web.api import create_web_app


@pytest.mark.asyncio
async def test_sqlite_repository_full_lifecycle() -> None:
    db = DatabaseManager(db_url="sqlite+aiosqlite:///:memory:")
    await db.init_db()

    prof = CandidateProfile(
        platform="twinby",
        user_id="u_db_1",
        name="Соня",
        age=24,
        bio="Спешелти кофе и джаз",
        distance_km=2.1,
        compatibility_score=91,
        photo_urls=["http://img/1.jpg"],
    )
    assert await db.is_already_swiped("u_db_1") is False
    await db.save_swipe(prof, SwipeDecision.LIKE, "Score 91", 91.0, is_match=True, is_dry_run=False, visual_hooks=["кофе"])
    assert await db.is_already_swiped("u_db_1") is True

    # Duplicate insert must NOT crash
    await db.save_swipe(prof, SwipeDecision.LIKE, "Dup", 91.0, is_match=True, is_dry_run=False)

    stats = await db.get_stats()
    assert stats["total_processed"] == 1
    assert stats["total_likes"] == 1
    assert stats["total_matches"] == 1
    assert stats["match_rate"] == 100.0
    assert len(await db.get_recent_swipes(10)) == 1
    assert len(await db.get_recent_matches(10)) == 1

    # Dialogue threads CRUD
    th = await db.get_or_create_thread("twinby:соня", "Соня", platform="twinby", profile_context="кофе")
    await db.append_message(th.id, "user", "Привет!")
    await db.append_message(th.id, "assistant", "привет)")
    await db.update_thread_meta(th.id, stage="rapport", bandit_arm="bold_tease")

    hist = await db.get_thread_history(th.id)
    assert len(hist) == 2 and hist[0]["role"] == "user" and hist[1]["role"] == "assistant"
    assert len(await db.list_threads()) == 1
    assert await db.delete_thread(th.id) is True
    assert len(await db.list_threads()) == 0
    await db.close()


def _candidate(platform: str) -> CandidateProfile:
    return CandidateProfile(
        platform=platform,
        user_id="u_shared",
        name="Аня",
        age=27,
        bio="виниловые пластинки",
        distance_km=4.0,
        compatibility_score=88,
        photo_urls=["http://img/2.jpg"],
    )


@pytest.mark.asyncio
async def test_swipe_history_is_unique_per_platform() -> None:
    """Тот же человек в двух приложениях — два кандидата, а не дубликат."""
    db = DatabaseManager(db_url="sqlite+aiosqlite:///:memory:")
    await db.init_db()

    await db.save_swipe(_candidate("twinby"), SwipeDecision.LIKE, "Score 88", 88.0)
    assert await db.is_already_swiped("u_shared", platform="twinby") is True
    assert await db.is_already_swiped("u_shared", platform="mamba") is False

    await db.save_swipe(_candidate("mamba"), SwipeDecision.LIKE, "Score 88", 88.0)
    rows = await db.get_recent_swipes(10)
    assert len(rows) == 2, f"вторая платформа потеряла запись: {rows}"
    assert {r["platform"] for r in rows} == {"twinby", "mamba"}

    # Повтор в той же платформе остаётся безвредным no-op.
    await db.save_swipe(_candidate("mamba"), SwipeDecision.LIKE, "Dup", 88.0)
    assert len(await db.get_recent_swipes(10)) == 2
    assert (await db.get_stats())["total_processed"] == 2
    await db.close()


@pytest.mark.asyncio
async def test_legacy_single_column_unique_index_is_replaced_on_upgrade(tmp_path: Path) -> None:
    """Старая БД с UNIQUE(target_user_id) переживает апгрейд, а не остаётся сломанной."""
    from sqlalchemy import text

    db_file = tmp_path / "legacy.db"
    db = DatabaseManager(db_url=f"sqlite+aiosqlite:///{db_file}")
    async with db.engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE swipe_history ("
                "id INTEGER PRIMARY KEY, platform VARCHAR(32) NOT NULL, target_user_id VARCHAR(64) NOT NULL,"
                "name VARCHAR(128) NOT NULL, age INTEGER NOT NULL, compatibility INTEGER NOT NULL,"
                "distance_km FLOAT NOT NULL, bio TEXT NOT NULL, visual_hooks_json TEXT NOT NULL,"
                "decision VARCHAR(16) NOT NULL, reason VARCHAR(512) NOT NULL, match_score FLOAT NOT NULL,"
                "is_match BOOLEAN NOT NULL, is_dry_run BOOLEAN NOT NULL,"
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL)"
            )
        )
        await conn.execute(
            text("CREATE UNIQUE INDEX ix_swipe_history_target_user_id "
                 "ON swipe_history (target_user_id)")
        )

    await db.init_db()

    await db.save_swipe(_candidate("twinby"), SwipeDecision.LIKE, "Score 88", 88.0)
    await db.save_swipe(_candidate("mamba"), SwipeDecision.LIKE, "Score 88", 88.0)
    assert len(await db.get_recent_swipes(10)) == 2
    await db.close()


def _gradient_png() -> bytes:
    import io

    from PIL import Image

    img = Image.new("RGB", (200, 400), (0, 0, 0))
    px = img.load()
    for y in range(0, 400, 8):
        for x in range(0, 200, 8):
            px[x, y] = (x % 255, y % 255, (x + y) % 255)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_vision_mode_records_match_from_match_popup(tmp_path: Path) -> None:
    """Визор-режим: мэтч видно только на следующем кадре (match_popup) — он обязан попасть в БД."""
    from filters.vision_card_parser import ParsedCardSchema

    db = DatabaseManager(db_url=f"sqlite+aiosqlite:///{tmp_path / 'match.db'}")
    await db.init_db()

    liked_profile = CandidateProfile(
        platform="twinby",
        user_id="u_match_1",
        name="Мия",
        age=26,
        bio="виниловые пластинки",
        distance_km=3.0,
        compatibility_score=92,
        photo_urls=["http://img/mia.jpg"],
    )
    liked_card = ParsedCardSchema(screen_type="profile", name="Мия", age=26, bio="винил", vibe_score=92)
    popup_card = ParsedCardSchema(
        screen_type="match_popup", is_profile_screen=False, reasoning="Взаимный мэтч", dismiss_button=(500, 900)
    )

    png = _gradient_png()
    dismissed: list = []

    class _Drv:
        backend = "adb"
        screen_size = (1080, 2400)

        async def capture_profile_views(self, include_second_view=False):
            return [png]

        async def execute_profile_action(self, is_like, like_button=None, pass_button=None):
            return "bezier_swipe"

        async def dismiss_popup(self, btn=None):
            dismissed.append(btn)

    parser = SimpleNamespace(parse_screenshot=AsyncMock(side_effect=[(liked_profile, liked_card), (None, popup_card)]))
    worker = SwipeWorker(
        db=db,
        filter_engine=ProfileFilterEngine(),
        ui_driver=_Drv(),
        vision_parser=parser,
        mode="ui_vision",
        platform="twinby",
        dry_run=False,
    )

    first = await worker.process_single_visual_screen()
    assert first["screen_type"] == "profile"
    assert (await db.get_stats())["total_matches"] == 0

    second = await worker.process_single_visual_screen()
    assert second["screen_type"] == "match_popup"
    assert dismissed == [(500, 900)]

    stats = await db.get_stats()
    assert stats["total_matches"] == 1, f"мэтч не записан: {stats}"
    assert stats["match_rate"] == 100.0
    matches = await db.get_recent_matches(10)
    assert [m["target_user_id"] for m in matches] == ["u_match_1"]

    # Попап не должен «съедать» следующий мэтч того же кандидата повторно.
    await db.close()


def test_fastapi_control_panel_endpoints_and_token_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = DatabaseManager(db_url=f"sqlite+aiosqlite:///{tmp_path / 'api_test.db'}")
    asyncio.run(db.init_db())

    mock_gw = AsyncMock()
    mock_gw.complete_chat = AsyncMock(return_value="Короткий стиль")
    mock_gw.complete_json = AsyncMock(
        side_effect=[
            {"stage": "icebreaker", "tactic": "кофе", "draft_reply": "привет!", "should_handoff": False, "handoff_summary": ""},
            {"approved": True, "critique": "", "messages_chunks": ["привет!"]},
        ]
    )
    agent = AutonomousChatAgent(gateway=mock_gw, bandit=PromptThompsonBandit(redis_client=None, state_file=str(tmp_path / "b.json")))
    fe = ProfileFilterEngine()
    worker = SwipeWorker(db=db, filter_engine=fe, mode="ui_vision", platform="twinby", dry_run=True)
    worker.last_screenshot_bytes = b"\x89PNG\r\n\x1a\nfakebytes"

    app = create_web_app(worker=worker, proxy_manager=GeoProxyManager([]), db=db, filter_engine=fe, chat_agent=agent)
    client = TestClient(app)

    # 1. Open mode (no WEB_API_TOKEN & isolated calendar env)
    monkeypatch.setattr(settings, "web_api_token", None)
    monkeypatch.delenv("GOOGLE_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_REFRESH_TOKEN", raising=False)
    assert client.get("/").status_code == 200
    assert client.get("/dashboard").status_code == 200
    assert client.get("/api/v1/health").json()["version"] == "3.9.0"
    assert len(client.get("/api/v1/platforms").json()) == 28
    assert client.get("/api/v1/status").status_code == 200
    assert client.get("/api/v1/worker/last-screenshot").status_code == 200

    # Live platform switch (valid + invalid 404)
    sw = client.post("/api/v1/worker/platform", json={"platform": "pure", "launch_on_device": False})
    assert sw.status_code == 200 and sw.json()["platform"] == "pure"
    assert client.post("/api/v1/worker/platform", json={"platform": "nonexistent_app"}).status_code == 404

    # Live filter update
    assert client.patch("/api/v1/filters", json={"min_compatibility": 80, "user_preferences": "кино"}).status_code == 200
    assert client.get("/api/v1/overview").json()["filters"]["min_compatibility"] == 80

    # Dialogue preview + memory + bandit reward + deletion
    rep = client.post("/api/v1/ai/reply", json={"thread_name": "Соня", "message": "Привет!"})
    assert rep.status_code == 200
    tid = rep.json()["thread_id"]
    arm = rep.json()["bandit_arm"]
    assert arm in PromptThompsonBandit.DEFAULT_ARMS
    assert len(client.get(f"/api/v1/dialogues/{tid}").json()) == 2
    assert client.post("/api/v1/bandits/reward", json={"arm": arm, "success": True}).status_code == 200
    assert client.get("/api/v1/bandits").json()[arm]["alpha"] == 2.0
    assert client.delete(f"/api/v1/dialogues/{tid}").json()["deleted"] is True

    # Calendar endpoints
    cal = client.get("/api/v1/calendar/slots")
    assert cal.status_code == 200 and "не настроен" in cal.json()["slots"]
    book = client.post("/api/v1/calendar/book", json={"slot_iso_string": "2026-11-21T19:00:00", "venue_name": "Surf", "girl_name": "Соня"})
    assert book.status_code == 200 and "не настроен" in book.json()["result"]

    # 2. Protected mode (WEB_API_TOKEN enabled!)
    monkeypatch.setattr(settings, "web_api_token", SecretStr("super-secret-token"))
    # Public routes stay open
    assert client.get("/api/v1/health").status_code == 200
    # Protected routes MUST reject missing or wrong token with 401
    assert client.get("/api/v1/overview").status_code == 401
    assert client.get("/api/v1/overview", headers={"X-API-Token": "wrong"}).status_code == 401
    assert client.get("/api/v1/worker/last-screenshot").status_code == 401
    # Valid X-API-Token header succeeds
    assert client.get("/api/v1/overview", headers={"X-API-Token": "super-secret-token"}).status_code == 200
    # Секрет не ездит в URL: картинка и всё остальное — только через заголовок.
    assert client.get("/api/v1/worker/last-screenshot?token=super-secret-token").status_code == 401
    assert client.get("/api/v1/worker/last-screenshot", headers={"X-API-Token": "super-secret-token"}).status_code == 200

    # WebSocket открывается одноразовым тикетом, а не токеном в query.
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live?token=super-secret-token"):
            pass
    ticket_res = client.get("/api/v1/ws-ticket", headers={"X-API-Token": "super-secret-token"})
    assert ticket_res.status_code == 200
    ticket = ticket_res.json()["ticket"]
    assert ticket and "super-secret" not in ticket
    with client.websocket_connect(f"/ws/live?ticket={ticket}") as ws:
        assert ws is not None
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/live?ticket={ticket}"):
            pass
    assert client.get("/api/v1/ws-ticket").status_code == 401
    asyncio.run(db.close())


@pytest.mark.asyncio
async def test_telegram_middleware_commands_callbacks_and_html_escaping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tg_admin_id", 777)
    monkeypatch.delenv("GOOGLE_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_REFRESH_TOKEN", raising=False)
    db = DatabaseManager(db_url=f"sqlite+aiosqlite:///{tmp_path / 'tg.db'}")
    await db.init_db()

    # 1. AdminOnlyMiddleware
    mw = AdminOnlyMiddleware()
    called = False
    async def _handler(event, data):
        nonlocal called
        called = True
        return "ok"

    assert await mw(_handler, SimpleNamespace(), {"event_from_user": SimpleNamespace(id=999)}) is None
    assert called is False
    assert await mw(_handler, SimpleNamespace(), {"event_from_user": SimpleNamespace(id=777)}) == "ok"
    assert called is True

    # 2. Commands & Callbacks with <3 / <script> HTML escaping check
    sent_texts: list[str] = []
    class _Msg:
        def __init__(self, text: str = ""):
            self.text = text
            self.reply_markup = None
        async def answer(self, text: str, **kw):
            sent_texts.append(text)
        async def edit_text(self, text: str, **kw):
            sent_texts.append(text)
        async def answer_document(self, doc, caption: str = "", **kw):
            sent_texts.append(caption)

    class _Cb:
        def __init__(self, data: str):
            self.data = data
            self.message = _Msg()
        async def answer(self, text: str = "", **kw):
            sent_texts.append(text)

    fe = ProfileFilterEngine()
    worker = SwipeWorker(db=db, filter_engine=fe, mode="ui_vision", platform="twinby", dry_run=True)
    worker.process_single_visual_screen = AsyncMock(return_value={"name": "Аня <3", "decision": "like"})

    await cmd_start(_Msg("/start"), worker)
    await cmd_step(_Msg("/step"), worker)
    assert any("&lt;3" in t for t in sent_texts)

    # /slots and /book
    await cmd_slots(_Msg("/slots"))
    await cmd_book(_Msg("/book bad"))
    await cmd_book(_Msg("/book 2026-11-21T19:00:00 | Surf | Соня"))
    assert any("не настроен" in t for t in sent_texts)

    # /backup
    bsvc = DatabaseBackupService(bot=None, db_path=str(tmp_path / "tg.db"))
    await cmd_backup(_Msg("/backup"), bsvc)
    assert any("Ручной бэкап" in t for t in sent_texts)

    # /reply with persistent memory + HTML escaping
    mock_gw = AsyncMock()
    mock_gw.complete_chat = AsyncMock(return_value="Кратко")
    mock_gw.complete_json = AsyncMock(
        side_effect=[
            {"stage": "rapport", "tactic": "кофе", "draft_reply": "привет <3", "should_handoff": False, "handoff_summary": ""},
            {"approved": True, "critique": "", "messages_chunks": ["привет <3"]},
        ]
    )
    agent = AutonomousChatAgent(gateway=mock_gw, bandit=PromptThompsonBandit(redis_client=None, state_file=str(tmp_path / "b.json")))
    await cmd_reply(_Msg("/reply Соня <script> | Привет!"), db, agent)
    assert any("&lt;script&gt;" in t and "&lt;3" in t for t in sent_texts)

    # Callbacks: start, stop, toggle dry_run, step, stats
    await cb_start(_Cb("worker:start"), worker)
    assert worker.is_running is True
    await cb_stop(_Cb("worker:stop"), worker)
    assert worker.is_running is False
    await cb_toggle_dry(_Cb("worker:toggle_dry_run"), worker)
    assert worker.dry_run is False
    await cb_step(_Cb("worker:step"), worker)
    await cb_stats(_Cb("stats:show"), db, worker)

    # Draft callbacks & VisualChat callbacks
    cw = ChatWorker(client=AsyncMock(), bot=AsyncMock(), chat_agent=agent, auto_send=False)
    cw.pending_drafts["d1"] = PendingDraft("d1", "m1", "Оля", "bio", [], ["ок"], "rapport")
    await cb_draft_send(_Cb("draft:send:d1"), cw)
    assert "d1" not in cw.pending_drafts
    mock_gw.complete_json = AsyncMock(
        side_effect=[
            {"stage": "rapport", "tactic": "шутка", "draft_reply": "новый черновик", "should_handoff": False, "handoff_summary": ""},
            {"approved": True, "critique": "", "messages_chunks": ["новый черновик"]},
        ]
    )
    cw.pending_drafts["d2"] = PendingDraft("d2", "m2", "Оля", "bio", [{"role": "user", "content": "привет"}], ["ок"], "rapport")
    await cb_draft_regen(_Cb("draft:regen:d2"), cw)
    assert cw.pending_drafts["d2"].chunks == ["новый черновик"]
    await cb_draft_skip(_Cb("draft:skip:d2"), cw)
    assert "d2" not in cw.pending_drafts

    vchat = VisualChatAssistant(ui_driver=AsyncMock(), db=db, chat_agent=agent, platform="twinby")
    vchat.capture_and_draft = AsyncMock(return_value={"ok": True, "draft_id": "v1", "girl_name": "Лера <3", "stage": "rapport", "chunks": ["привет"]})
    vchat.send_draft = AsyncMock(return_value={"sent": True, "girl_name": "Лера <3", "chunks": ["привет"]})
    await cmd_chatstep(_Msg("/chatstep"), vchat)
    await cb_vchat_send(_Cb("vchat:send:v1"), vchat)
    await cb_vchat_skip(_Cb("vchat:skip:v2"), vchat)

    # Match & dry-run preview notifications escape HTML
    fake_bot = AsyncMock()
    prof = CandidateProfile(platform="twinby", user_id="p1", name="Лера <3", age=23, bio="a & b", photo_urls=["u"])
    await send_match_notification(fake_bot, prof, 92.0, "a < b")
    await send_dry_run_preview(fake_bot, prof, SwipeDecision.LIKE, 92.0, "a < b", dry_run=True)
    assert fake_bot.send_message.await_count == 2
    for call in fake_bot.send_message.await_args_list:
        txt = call.kwargs["text"]
        assert "&lt;3" in txt and "a &lt; b" in txt
    await db.close()


def test_telegram_command_menu_covers_handlers_and_default_scope() -> None:
    """Меню команд: ни выдуманных пунктов, ни потерянных, и обязательно копия в default-скоупе.

    Клиент Telegram показывает скоуп своего языка интерфейса, а при его отсутствии откатывается на
    default-скоуп (set_my_commands без language_code) — без него меню пусто у всех, кто не ru/en.
    """
    source = Path("bot/telegram.py").read_text(encoding="utf-8")
    handled = set()
    for args in re.findall(r"Command\(([^)]*)\)", source):
        handled.update(re.findall(r'"([a-z]+)"', args))
    assert handled, "в handler'ах не нашлось ни одной команды"

    for language, commands in BOT_COMMANDS.items():
        names = {cmd.command for cmd in commands}
        assert names == handled, f"меню {language} разошлось с handler'ами: {names ^ handled}"
        assert all(cmd.description and len(cmd.description) <= 256 for cmd in commands)
        assert all(cmd.command.islower() and len(cmd.command) <= 32 for cmd in commands)

    bot = AsyncMock()
    summary = asyncio.run(register_bot_commands(bot))
    calls = bot.set_my_commands.await_args_list
    assert [call.kwargs.get("language_code") for call in calls] == ["ru", "en", None]
    assert calls[-1].args[0] == BOT_COMMANDS["ru"], "default-скоуп обязан повторять русское меню"
    assert summary == {"ru": len(BOT_COMMANDS["ru"]), "en": len(BOT_COMMANDS["en"]), "default": len(BOT_COMMANDS["ru"])}


@pytest.mark.asyncio
async def test_driver_reports_action_not_sent_without_a_device() -> None:
    """Нет сессии Appium / нет страницы Playwright — жест не доехал, драйвер обязан это вернуть."""
    from core.ui_driver import MobileUIDriverFallback

    drv = MobileUIDriverFallback(device_udid="dev-x", backend="appium")
    assert drv._session_id is None
    assert await drv.swipe_with_bezier_curve(is_like=True) is False, "свайп без сессии засчитан как выполненный"
    assert await drv.execute_profile_action(is_like=True, like_button=(500, 500)) is None
    assert await drv.execute_profile_action(is_like=False) is None

    web = MobileUIDriverFallback(backend="playwright")
    assert await web.execute_profile_action(is_like=True) is None


@pytest.mark.asyncio
async def test_worker_does_not_count_actions_the_device_never_received(tmp_path: Path) -> None:
    """Панель не имеет права тратить лимиты и копить мэтчи по действиям, которых не было."""
    from filters.vision_card_parser import ParsedCardSchema

    db = DatabaseManager(db_url=f"sqlite+aiosqlite:///{tmp_path / 'nodev.db'}")
    await db.init_db()
    profile = _candidate("twinby")
    card = ParsedCardSchema(screen_type="profile", name=profile.name, age=profile.age, bio=profile.bio, vibe_score=88)

    class _NoDeviceDrv:
        backend = "appium"
        screen_size = (1080, 2400)

        async def capture_profile_views(self, include_second_view=False):
            return [_gradient_png()]

        async def execute_profile_action(self, is_like, like_button=None, pass_button=None):
            return None

        async def dismiss_popup(self, btn=None):
            return None

    worker = SwipeWorker(
        db=db,
        filter_engine=ProfileFilterEngine(),
        ui_driver=_NoDeviceDrv(),
        vision_parser=SimpleNamespace(parse_screenshot=AsyncMock(return_value=(profile, card))),
        mode="ui_vision",
        platform="twinby",
        dry_run=False,
    )
    counted = Mock()
    worker.humanizer.record_action = counted

    res = await worker.process_single_visual_screen()
    assert res["screen_type"] == "profile"
    assert res["decision"] == "like", f"профиль должен лайкаться: {res}"
    assert res["action_used"] == "not_sent", f"панель приписала действие: {res}"
    counted.assert_not_called()
    assert worker._pending_match is None, "несуществующий лайк стал ожидаемым мэтчем"
    assert (await db.get_stats())["total_matches"] == 0


@pytest.mark.asyncio
async def test_ui_only_platform_without_session_sends_nothing(tmp_path: Path) -> None:
    """UI-only платформы (hinge) в api-режиме: нет сессии — ноль действий и ноль лимитов."""
    db = DatabaseManager(db_url=f"sqlite+aiosqlite:///{tmp_path / 'uionly.db'}")
    await db.init_db()
    client = SimpleNamespace(swipe=AsyncMock(return_value={"is_match": True}))

    class _Drv:
        backend = "appium"

        def __init__(self, sent: bool) -> None:
            self.sent = sent

        async def swipe_with_bezier_curve(self, is_like, screen_w=None, screen_h=None):
            return self.sent

    worker = SwipeWorker(
        db=db,
        filter_engine=ProfileFilterEngine(),
        client=client,
        ui_driver=_Drv(False),
        mode="api",
        platform="hinge",
        dry_run=False,
    )
    counted = Mock()
    worker.humanizer.record_action = counted

    assert await worker._perform_swipe(_candidate("hinge"), True) is False
    counted.assert_not_called()
    client.swipe.assert_not_awaited()

    worker.ui_driver = _Drv(True)
    assert await worker._perform_swipe(_candidate("hinge"), True) is False, "UI-only не придумывает мэтч"
    assert counted.call_count == 1, "ушедший жест не засчитан в лимиты"
    client.swipe.assert_not_awaited()

    assert await worker._perform_swipe(_candidate("twinby"), True) is True, "api-мэтч потерян"
    assert counted.call_count == 2
    client.swipe.assert_awaited_once()


class _StalledSocket:
    """Клиент, который перестал читать: его send_text висит навсегда."""

    def __init__(self) -> None:
        self._gate: asyncio.Event = asyncio.Event()

    async def send_text(self, message: str) -> None:
        await self._gate.wait()


class _GoodSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, message: str) -> None:
        self.sent.append(message)


class _BrokenSocket:
    async def send_text(self, message: str) -> None:
        raise RuntimeError("socket is closed")


async def test_publish_does_not_wait_for_a_client_that_stopped_reading() -> None:
    """Одна зависшая вкладка панели не имеет права тормозить рабочий цикл воркера."""
    from web.events import RealtimeEventBus

    bus = RealtimeEventBus()
    good, stalled, broken = _GoodSocket(), _StalledSocket(), _BrokenSocket()
    bus._connections.update({good, stalled, broken})

    await asyncio.wait_for(bus.publish("swipe", {"decision": "like"}), timeout=5)

    assert good.sent and '"swipe"' in good.sent[0]
    assert stalled not in bus._connections, "молчаливый клиент остался в шине"
    assert broken not in bus._connections, "сломанный клиент остался в шине"
    assert bus._connections == {good}


async def test_stalled_subscribers_cost_the_bus_one_timeout_not_each() -> None:
    """Восемь молчаливых вкладок должны стоить шине один таймаут: по таймауту на каждого — это очередь."""
    from web.events import SEND_TIMEOUT_SECONDS, RealtimeEventBus

    bus = RealtimeEventBus()
    stalled = [_StalledSocket() for _ in range(8)]
    bus._connections.update(stalled)

    started = time.monotonic()
    await asyncio.wait_for(bus.publish("swipe", {"decision": "like"}), timeout=12)
    took = time.monotonic() - started

    assert took < SEND_TIMEOUT_SECONDS + 1.5, f"разнос занял {took:.2f}s — подписчики ждут по очереди"
    assert not bus._connections, "зависшие клиенты не убраны из шины"
