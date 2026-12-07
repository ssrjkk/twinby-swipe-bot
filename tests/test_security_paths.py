import asyncio
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai import calendar_tool
from config import private_file_is_owner_only, restrict_to_owner, upsert_env_values, windows_account, write_private_text
from core.adapters import declarative_client
from core.adapters.declarative_client import DeclarativeRestDatingClient
from core.safe_names import safe_filename
from tools import har_importer
from tools.har_importer import export_api_profile_from_har


class TestFilenameConfinement(unittest.TestCase):
    def test_safe_filename_accepts_only_plain_names(self) -> None:
        self.assertEqual(safe_filename("RealApp"), "realapp")
        self.assertEqual(safe_filename("real-app_2"), "real-app_2")
        self.assertEqual(safe_filename("realapp.json"), "realapp.json")

    def test_safe_filename_rejects_paths_and_traversal(self) -> None:
        for candidate in ("../secret.json", "/tmp/secret.json", "nested/profile.json", "..\\secret.json"):
            with self.assertRaises(ValueError):
                safe_filename(candidate)

    def test_profile_loader_uses_the_fixed_profiles_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            with patch.object(declarative_client, "API_PROFILES_DIR", base):
                with self.assertRaises(ValueError):
                    DeclarativeRestDatingClient.from_profile_file(str(outside))
                inside = base / "realapp.json"
                inside.write_text("{}", encoding="utf-8")
                with self.assertRaises(ValueError):
                    DeclarativeRestDatingClient.from_profile_file("realapp.json")

    def test_har_export_rejects_platform_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            har = Path(tmp) / "capture.har"
            har.write_text('{"log":{"entries":[]}}', encoding="utf-8")
            with patch.object(har_importer, "API_PROFILES_DIR", Path(tmp) / "out"):
                with self.assertRaises(ValueError):
                    export_api_profile_from_har(str(har), platform="../escape")


class TestCalendarErrorDisclosure(unittest.TestCase):
    def test_calendar_failures_return_generic_messages(self) -> None:
        with patch.dict(os.environ, {"GOOGLE_ACCESS_TOKEN": "test"}), patch.object(
            calendar_tool, "_get_calendar_service", side_effect=RuntimeError("secret /internal/path")
        ):
            self.assertNotIn("secret", asyncio.run(calendar_tool.list_busy_slots()))
            self.assertNotIn("secret", asyncio.run(calendar_tool.book_dating_event("2026-11-26T10:00:00+03:00", "Cafe", "Test")))


class TestPrivateEnvWrites(unittest.TestCase):
    def test_runtime_env_writes_use_the_private_helper(self) -> None:
        root = Path(__file__).resolve().parent.parent
        config_src = (root / "config.py").read_text(encoding="utf-8")
        cli_src = (root / "cli.py").read_text(encoding="utf-8")
        self.assertIn("def write_private_text", config_src)
        self.assertIn("write_private_text(env_path", cli_src)
        self.assertIn("os.chmod(backup, 0o600)", cli_src)

    def test_env_writes_are_private_and_single_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            write_private_text(path, "TOKEN=secret\n")
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            upsert_env_values({"LLM_API_KEY": "first\nsecond"}, path)
            text = path.read_text(encoding="utf-8")
            self.assertIn("LLM_API_KEY=firstsecond", text)
            self.assertNotIn("\nsecond", text)
            self.assertEqual(text.splitlines()[-1], "LLM_API_KEY=firstsecond")
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_owner_only_check_agrees_with_the_real_acl(self) -> None:
        """На Windows mode 0600 — фикция: проверка обязана смотреть ACL, а не биты режима."""
        if os.name != "nt" or shutil.which("icacls") is None:
            self.skipTest("icacls есть только на Windows")
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.env"
            plain.write_text("TOKEN=secret\n", encoding="utf-8")
            inherited = "(I)" in subprocess.run(
                ["icacls", str(plain)], capture_output=True, text=True, errors="replace"
            ).stdout
            self.assertEqual(private_file_is_owner_only(plain), not inherited, "проверка видит ACL иначе, чем icacls")

            priv = Path(tmp) / ".env"
            write_private_text(priv, "TOKEN=secret\n")
            self.assertTrue(private_file_is_owner_only(priv), "после записи файл всё ещё читают чужие учётные записи")
            out = subprocess.run(["icacls", str(priv)], capture_output=True, text=True, errors="replace").stdout
            self.assertNotIn("(I)", out, f"наследуемые ACE не сняты: {out}")
            self.assertIn(windows_account(), out, f"текущий аккаунт потерял доступ: {out}")

    def test_windows_hardening_branch_spawns_icacls(self) -> None:
        """Ветка Windows обязана вызывать icacls списком аргументов, а не через оболочку."""
        seen: dict = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            seen["kwargs"] = kwargs
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / ".env"
            target.write_text("TOKEN=secret\n", encoding="utf-8")
            with patch("config._on_windows", return_value=True), patch(
                "config.shutil.which", return_value="icacls"
            ), patch("config.subprocess.run", side_effect=fake_run), patch.dict(
                os.environ, {"USERNAME": "tester", "USERDOMAIN": "TESTDOMAIN"}, clear=False
            ):
                self.assertTrue(restrict_to_owner(target))
        argv = seen["cmd"]
        self.assertTrue(all(isinstance(a, str) for a in argv), argv)
        self.assertEqual(argv[0], "icacls")
        self.assertIn("/inheritance:r", argv, "наследование ACE никто не снимает")
        self.assertIn("/grant:r", argv)
        self.assertTrue(argv[-1].endswith(":F"), f"доступ выдаётся не текущему аккаунту: {argv}")
        self.assertIn("TESTDOMAIN", argv[-1], "grantee без домена — icacls возьмёт не того пользователя")
        self.assertFalse(seen["kwargs"].get("shell", False), "icacls запускается через оболочку")

    def test_posix_branch_never_spawns_a_process(self) -> None:
        if os.name == "nt":
            self.skipTest("проверяется ветка POSIX")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / ".env"
            target.write_text("TOKEN=secret\n", encoding="utf-8")
            with patch("config.subprocess.run", side_effect=AssertionError("лишний запуск процесса")):
                self.assertTrue(restrict_to_owner(target))
            self.assertTrue(private_file_is_owner_only(target))
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)


class TestEnterpriseComposeHardening(unittest.TestCase):
    """Стек docker-compose.enterprise.yml обязан падать сразу и по-человечески, а не креш-лупом."""

    def setUp(self) -> None:
        root = Path(__file__).resolve().parent.parent
        self.compose = (root / "docker-compose.enterprise.yml").read_text(encoding="utf-8")
        self.env_example = (root / ".env.example").read_text(encoding="utf-8")

    def test_no_committed_service_password(self) -> None:
        self.assertNotIn("heart3_secret_password", self.compose)
        self.assertIn("${POSTGRES_PASSWORD:?", self.compose)

    def test_public_bind_requires_a_token(self) -> None:
        # 0.0.0.0 без WEB_API_TOKEN = RuntimeError в main и вечный restart: unless-stopped.
        self.assertIn("${WEB_API_TOKEN:?", self.compose)

    def test_published_ports_stay_on_loopback(self) -> None:
        bare = [m for m in re.findall(r'-\s*"([^"]+)"', self.compose) if re.fullmatch(r"\d+:\d+", m)]
        self.assertEqual(bare, [], f"порты наружу без 127.0.0.1: {bare}")

    def test_env_example_documents_the_required_vars(self) -> None:
        for var in ("POSTGRES_PASSWORD", "WEB_API_TOKEN"):
            self.assertIn(var, self.env_example, f"{var} нужен docker-compose, но не описан в .env.example")


class TestPanelAndBotSecretHandling(unittest.TestCase):
    """Токен сравнивается постоянно по времени, метрики не торчат наружу, секреты не светятся."""

    def test_token_check_uses_constant_time_compare(self) -> None:
        root = Path(__file__).resolve().parent.parent
        src = (root / "web/api.py").read_text(encoding="utf-8")
        self.assertIn("import hmac", src)
        self.assertIn("hmac.compare_digest", src)
        self.assertNotIn("supplied != expected", src)
        self.assertNotIn("token != expected", src)

    def test_metrics_server_listens_on_loopback(self) -> None:
        from core import metrics

        with patch.object(metrics, "start_http_server") as started:
            metrics.start_metrics_server(9999)
        self.assertEqual(started.call_args.args[0], 9999)
        addr = (started.call_args.kwargs.get("addr") or "").strip()
        self.assertIn(addr, {"127.0.0.1", "::1", "localhost"}, f"метрики открыты на {addr!r}")

    def test_masked_key_reveals_at_most_four_chars(self) -> None:
        from ai.universal_llm import mask_api_key

        masked = mask_api_key("sk-proj-PrivateSecret12345")
        self.assertNotIn("Secret", masked)
        self.assertLessEqual(len(masked.replace("*", "")), 4)

    def test_bot_errors_do_not_quote_internals(self) -> None:
        import asyncio

        from bot.telegram import cmd_step
        from core.worker import SwipeWorker
        from database.repository import DatabaseManager
        from filters.engine import ProfileFilterEngine

        sent: list[str] = []

        class _Msg:
            text = "/step"
            reply_markup = None

            async def answer(self, text: str, **kw) -> None:
                sent.append(text)

        worker = SwipeWorker(
            db=DatabaseManager(db_url="sqlite+aiosqlite:///:memory:"),
            filter_engine=ProfileFilterEngine(),
            mode="ui_vision",
            platform="twinby",
            dry_run=True,
        )

        async def boom() -> dict:
            raise RuntimeError("Oшибка в /home/user/secrets: token=abc")

        worker.process_single_visual_screen = boom
        asyncio.run(cmd_step(_Msg(), worker))
        self.assertEqual(len(sent), 1)
        self.assertNotIn("secrets", sent[0])
        self.assertNotIn("abc", sent[0])
        self.assertNotIn("/home/user", sent[0])


class TestTestCountingAuthority(unittest.TestCase):
    """AST-подсчёт stdlib-набора обязан совпадать с discovery, иначе README считает не то."""

    def test_ast_count_matches_discovery(self) -> None:
        root = Path(__file__).resolve().parent.parent
        spec = importlib.util.spec_from_file_location("check_docs_claims", root / "scripts" / "check_docs_claims.py")
        self.assertIsNotNone(spec, "scripts/check_docs_claims.py не найден")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_stdlib_*.py")
        self.assertEqual(
            module.stdlib_total(),
            suite.countTestCases(),
            "AST и discovery разошлись: в stdlib-наборе появились тесты, добавляемые на лету",
        )

    def test_purity_check_runs_in_its_own_process(self) -> None:
        """Блокиратор импортов живёт в отдельном процессе: в текущем он сломал бы остальные тесты."""
        root = Path(__file__).resolve().parent.parent
        res = subprocess.run(
            [sys.executable, str(root / "scripts" / "check_stdlib_purity.py"), "--count"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(res.returncode, 0, f"check_stdlib_purity.py --count упал: {res.stderr[-300:]}")
        numbers = [ln.strip() for ln in res.stdout.splitlines() if ln.strip().isdigit()]
        self.assertTrue(numbers, f"скрипт не вернул число: {res.stdout[-300:]}")
        self.assertGreater(int(numbers[-1]), 0, "без внешних пакетов не проходит ни один тест")
        self.assertLess(int(numbers[-1]), 500, "подсчёт выглядет мусорным")


if __name__ == "__main__":
    unittest.main()
