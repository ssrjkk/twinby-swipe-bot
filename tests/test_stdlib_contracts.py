"""Контрактные и статические проверки целостности репозитория <3.
Запускаются без внешних зависимостей: `python -m unittest tests/test_stdlib_contracts.py` или `pytest`.
"""
import ast
import importlib.util
import py_compile
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_DOCS_CLAIMS: object | None = None


def _docs_claims_module():
    """CI-скрипт гейта импортируется по пути, а не по имени: tests/ не часть пакета."""
    global _DOCS_CLAIMS
    if _DOCS_CLAIMS is None:
        spec = importlib.util.spec_from_file_location("check_docs_claims", ROOT / "scripts" / "check_docs_claims.py")
        assert spec is not None and spec.loader is not None, "scripts/check_docs_claims.py не найден"
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _DOCS_CLAIMS = module
    return _DOCS_CLAIMS


class TestRepositoryContracts(unittest.TestCase):
    def test_01_all_python_files_compile_and_no_bare_except_or_strenum(self) -> None:
        py_files = sorted(ROOT.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 35)
        for pf in py_files:
            if "__pycache__" in pf.parts or ".venv" in pf.parts:
                continue
            py_compile.compile(str(pf), doraise=True)
            src = pf.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(pf.relative_to(ROOT)))
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    self.assertIsNotNone(node.type, f"Bare except found in {pf}:{node.lineno}")
            if pf.name != "test_stdlib_contracts.py":
                self.assertNotIn("StrEnum", src, f"Python 3.10 incompatibility (StrEnum) in {pf}")
                self.assertNotIn("twinby_bot.db", src, f"Stale DB name in {pf}")

    def test_02_config_and_env_example_100_percent_parity(self) -> None:
        cfg_tree = ast.parse((ROOT / "config.py").read_text(encoding="utf-8"))
        cfg_fields = set()
        for node in ast.walk(cfg_tree):
            if isinstance(node, ast.ClassDef) and node.name == "Settings":
                for item in node.body:
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                        if item.target.id != "model_config":
                            cfg_fields.add(item.target.id.upper())
        env_keys = set(re.findall(r"^([A-Z0-9_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), flags=re.M))
        missing = cfg_fields - env_keys
        self.assertEqual(missing, set(), f"Missing fields in .env.example: {missing}")

    def test_03_landing_pages_synced_and_pink_bubble_design_preserved(self) -> None:
        root_idx = (ROOT / "index.html").read_text(encoding="utf-8")
        static_idx = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
        dash = (ROOT / "web/static/dashboard.html").read_text(encoding="utf-8")

        self.assertEqual(root_idx, static_idx, "index.html and web/static/index.html diverged!")
        for page_name, html_text in [("index.html", root_idx), ("dashboard.html", dash)]:
            self.assertIn("#fffbfc", html_text, f"Light theme #fffbfc missing in {page_name}")
            self.assertIn(".orb", html_text, f"Floating pink bubbles (.orb) missing in {page_name}")
            self.assertIn("#e11d48", html_text, f"Rose accent missing in {page_name}")

    def test_04_dashboard_routes_and_security_escaping(self) -> None:
        api_src = (ROOT / "web/api.py").read_text(encoding="utf-8")
        dash_src = (ROOT / "web/static/dashboard.html").read_text(encoding="utf-8")
        bot_src = (ROOT / "bot/telegram.py").read_text(encoding="utf-8")
        cw_src = (ROOT / "core/chat_worker.py").read_text(encoding="utf-8")

        api_routes = set(re.findall(r'@app\.(?:get|post|patch|put|delete|websocket)\("([^"]+)"', api_src))
        js_calls = set(re.findall(r"fetchJson\([\'\"](/api/[^\'\"?]+)", dash_src)) | set(re.findall(r"apiPost\([\'\"](/api/[^\'\"]+)", dash_src))
        self.assertTrue(js_calls.issubset(api_routes), f"Dashboard calls unknown API routes: {js_calls - api_routes}")
        self.assertIn("escapeHtml(", dash_src)
        self.assertIn("X-API-Token", dash_src)
        self.assertIn("ws-ticket", dash_src)
        self.assertNotIn("&token=", dash_src)
        self.assertNotIn("token=${", dash_src)
        self.assertIn("html.escape(", bot_src)
        self.assertIn("html.escape(", cw_src)

    def test_05_repo_metadata_workflows_scripts_and_agent_guide(self) -> None:
        for req in [
            "AGENT_INTEGRATION_GUIDE.md",
            "README.md",
            "pyproject.toml",
            "requirements.txt",
            "requirements-dev.txt",
            "Dockerfile",
            "Makefile",
            ".gitignore",
            ".gitattributes",
            ".dockerignore",
            ".env.example",
            ".github/workflows/ci.yml",
            ".github/workflows/pages.yml",
            "scripts/check_docs_claims.py",
            "scripts/check_stdlib_purity.py",
            "scripts/sync_to_repo.py",
            "scripts/apply_to_repo.sh",
            "scripts/apply_to_repo.ps1",
        ]:
            self.assertTrue((ROOT / req).exists(), f"Missing required repo asset: {req}")

        # Use the public project metadata, not private/local session artifacts.
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        version_match = re.search(r'^version = "([^"]+)"$', pyproject, flags=re.M)
        self.assertIsNotNone(version_match, "Missing project version in pyproject.toml")
        assert version_match is not None
        ver = version_match.group(1)
        self.assertIn(f'version="{ver}"', (ROOT / "web/api.py").read_text(encoding="utf-8"))
        self.assertIn(f"v{ver}", (ROOT / "cli.py").read_text(encoding="utf-8"))

        # Verify bash syntax of apply_to_repo.sh when bash is installed
        if shutil.which("bash"):
            res = subprocess.run(["bash", "-n", str(ROOT / "scripts/apply_to_repo.sh")], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"bash -n failed: {res.stderr}")



    def test_06_pyproject_packaging_includes_top_level_modules_and_static_html(self) -> None:
        pyp = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('py-modules = ["cli", "config", "main"]', pyp)
        self.assertIn('[tool.setuptools.package-data]', pyp)
        self.assertIn('web = ["static/*.html"]', pyp)

    def test_07_dockerfile_and_compose_have_non_root_user_and_healthchecks(self) -> None:
        df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        dc = (ROOT / "docker-compose.enterprise.yml").read_text(encoding="utf-8")
        self.assertIn("USER heart3", df)
        self.assertIn("HEALTHCHECK", df)
        self.assertIn("/api/v1/health", df)
        self.assertGreaterEqual(dc.lower().count("healthcheck:"), 3)

    def test_08_zero_unused_settings_in_runtime_code(self) -> None:
        cfg_tree = ast.parse((ROOT / "config.py").read_text(encoding="utf-8"))
        cfg_fields = []
        for node in ast.walk(cfg_tree):
            if isinstance(node, ast.ClassDef) and node.name == "Settings":
                for item in node.body:
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                        if item.target.id != "model_config":
                            cfg_fields.append(item.target.id)
        runtime_src = ""
        for pf in ROOT.rglob("*.py"):
            if pf.name != "config.py" and "tests" not in pf.parts:
                runtime_src += pf.read_text(encoding="utf-8") + "\n"
        unused = [f for f in cfg_fields if f"settings.{f}" not in runtime_src]
        self.assertEqual(unused, [], f"Unused config.py settings: {unused}")

    def test_09_dashboard_uses_dynamic_28_platforms_and_calendar(self) -> None:
        dash = (ROOT / "web/static/dashboard.html").read_text(encoding="utf-8")
        self.assertIn("/api/v1/platforms", dash)
        self.assertIn("/api/v1/calendar/slots", dash)

    def test_10_startup_checks_bind_before_uvicorn_and_menu_before_polling(self) -> None:
        """Порядок запуска в main(): защита bind'а раньше сервера, меню команд раньше polling'а.

        Сами по себе guard_public_bind и register_bot_commands бесполезны, если их никто не зовёт,
        поэтому проверяется именно вызов и его место, а не только существование функции.
        """
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        calls: dict[str, int] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in {"guard_public_bind", "register_bot_commands", "Config", "start_polling"}:
                calls.setdefault(name, node.lineno)
        self.assertEqual(
            sorted(calls),
            ["Config", "guard_public_bind", "register_bot_commands", "start_polling"],
            f"main() потерял обязательный вызов: нашлось {sorted(calls)}",
        )
        self.assertLess(calls["guard_public_bind"], calls["Config"], "открытый bind проверяется уже после сборки сервера")
        self.assertLess(calls["register_bot_commands"], calls["start_polling"], "меню команд грузится после старта polling'а")

    def test_11_readme_test_counts_match_the_real_suite(self) -> None:
        """Числа тестов в обоих README совпадают с фактом и друг с другом.

        Сколько собирает pytest, проверяет только CI-скрипт: запускать сбор из-под
        теста нельзя — на голом venv без pytest он просто упадёт.
        """
        module = _docs_claims_module()
        stdlib = module.stdlib_total()
        pure = module.purity_total()
        self.assertGreater(stdlib, 40, "подсчёт по AST нашёл подозрительно мало тестов")
        self.assertLessEqual(pure, stdlib, "«без внешних пакетов» не может быть больше всего stdlib-набора")
        self.assertGreater(pure, 0, "ни один stdlib-тест не проходит без внешних пакетов")
        seen: list[tuple[int, int, int]] = []
        for name, pattern in module.CLAIMS:
            text = (ROOT / name).read_text(encoding="utf-8")
            match = pattern.search(text)
            self.assertIsNotNone(match, f"{name}: пропала строка с числами тестов")
            claims = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
            seen.append(claims)
            self.assertEqual(claims[1], stdlib, f"{name}: врёт про размер stdlib-набора")
            self.assertEqual(claims[2], pure, f"{name}: врёт про число тестов без внешних пакетов")
        self.assertEqual(len(set(seen)), 1, f"два README расходятся в числах: {seen}")

    def test_12_ci_gates_and_dev_dependency_parity(self) -> None:
        """Гейты CI существуют, а список тестовых зависимостей не разъезжается между файлами."""
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        pages = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
        attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("check_docs_claims.py", ci, "CI перестал сверять числа тестов в README")
        self.assertIn("check_stdlib_purity.py", ci, "CI перестал проверять, что stdlib-тесты правда идут без внешних пакетов")
        self.assertRegex(ci, r"--cov-fail-under=(\d+)", "CI потерял порог покрытия")
        self.assertRegex(pages, r"paths:\s*\[[^\]]*'index\.html'", "правка корневого index.html не триггерит деплой Pages")
        self.assertIn("*.html text eol=lf", attrs, "лендинг может приехать с CRLF и разъехаться байт-в-байт")
        self.assertIn("*.png binary", attrs, "og-card.png подпадает под нормализацию переносов")

        dev = {
            re.split(r"[<>=!;\[]", line.split("#")[0].strip())[0]
            for line in (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("-r")
        }
        pyp = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        block = re.search(r"^test = \[(.*?)\]", pyp, re.S | re.M)
        self.assertIsNotNone(block, "в pyproject.toml пропал extra test")
        extra = {re.split(r"[<>=!;\[]", dep.strip('" '))[0] for dep in block.group(1).splitlines() if dep.strip()}
        self.assertEqual(dev, extra, f"тестовые зависимости разъехались: requirements-dev.txt {dev ^ extra}")

    def test_13_docs_claims_parser_handles_both_collect_only_shapes(self) -> None:
        """Разбор `--collect-only -q` обязан ловить и сводку, и список id — иначе гейт молчит."""
        module = _docs_claims_module()
        self.assertEqual(module.parse_collected("128 tests collected in 3.21s"), 128)
        self.assertEqual(module.parse_collected("1 test collected in 0.10s"), 1)
        self.assertEqual(module.parse_collected("tests/a.py::test_one\ntests/a.py::test_two\n"), 2)
        self.assertIsNone(module.parse_collected("no tests ran in 0.01s"))
        self.assertGreaterEqual(module.stdlib_total(), 40, "stdlib_total() перестал находить набор")


    def test_14_landing_platform_table_matches_the_registry(self) -> None:
        """Лендинг не вправе обещать приложения, которых нет в реестре, и умалчивать те, что есть.

        Реестр импортируется, а не парсится: `core/adapters_registry` живёт на чистом stdlib,
        так что проверка проходит и в голом venv, и под блокиратором внешних пакетов.
        """
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from core.adapters_registry import GLOBAL_DATING_REGISTRY

        html = (ROOT / "index.html").read_text(encoding="utf-8")
        table = re.search(r"<table.*?</table>", html, re.S)
        self.assertIsNotNone(table, "на лендинге пропала таблица платформ")

        aliases: dict[str, str] = {}
        for pid, spec in GLOBAL_DATING_REGISTRY.items():
            for form in {spec.name, spec.name.split(" (")[0], pid, pid.replace("_", " "), pid.upper()}:
                aliases[form.lower()] = pid

        promised: set[str] = set()
        for row in re.findall(r"<tr>(.*?)</tr>", table.group(0), re.S)[1:]:
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            if len(cells) < 2:
                continue
            for token in re.split(r"\s*/\s*", re.sub(r"<[^>]+>", "", cells[1]).strip()):
                if token:
                    promised.add(token)

        def resolve(token: str) -> str | None:
            for form in {token, token.split(" (")[0]}:
                if form.lower() in aliases:
                    return aliases[form.lower()]
            return None

        unknown = sorted(t for t in promised if resolve(t) is None)
        self.assertEqual(unknown, [], f"лендинг обещает приложения вне реестра: {unknown}")
        covered = {resolve(t) for t in promised}
        missing = sorted(set(GLOBAL_DATING_REGISTRY) - covered)
        self.assertEqual(missing, [], f"реестр поддерживает, а лендинг молчит: {missing}")


if __name__ == "__main__":
    unittest.main()
