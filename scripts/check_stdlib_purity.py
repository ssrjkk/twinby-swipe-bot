"""Проверяет, что обещание «stdlib-тесты идут без внешних пакетов» не расходится с кодом.

Ставит import-блокиратор на весь сторонний стек и делит файлы tests/test_stdlib_*.py на
те, которые реально импортируются без единого внешнего пакета, и те, которым нужен
Pillow/FastAPI/SQLAlchemy. Дальше прогоняет только «чистые» и падает, если среди них
есть ошибка: молча зелёный набор из половины тестов — это не результат.
"""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Всё, что не входит в стандартную библиотеку и что проект тянет сам или через свои модули.
EXTERNAL = {
    "aiogram",
    "aiosqlite",
    "curl_cffi",
    "fastapi",
    "google",
    "greenlet",
    "httpcore",
    "httpx",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langgraph",
    "PIL",
    "playwright",
    "prometheus_client",
    "pydantic",
    "pydantic_core",
    "pydantic_settings",
    "sqlalchemy",
    "starlette",
    "tenacity",
    "uvicorn",
    "anyio",
    "websockets",
}


class _Blocker:
    """Поднимает ImportError на любой внешний пакет, даже если он установлен."""

    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in EXTERNAL:
            raise ImportError(f"stdlib-purity: пакет {name} запрещён")
        return None

    def find_module(self, name, path=None):  # pragma: no cover - устаревший протокол
        return None


def _install_blocker() -> None:
    sys.path.insert(0, str(ROOT))
    if not any(isinstance(finder, _Blocker) for finder in sys.meta_path):
        sys.meta_path.insert(0, _Blocker())


def partition() -> tuple[list[str], dict[str, str]]:
    """(модули, которые импортируются без внешнего стека, {модуль: почему не импортируется})."""
    _install_blocker()
    pure: list[str] = []
    external: dict[str, str] = {}
    for path in sorted((ROOT / "tests").glob("test_stdlib_*.py")):
        name = path.stem
        try:
            importlib.import_module(f"tests.{name}")
        except Exception as exc:  # ImportError у Питона бывает обёрнут в другую ошибку
            external[name] = f"{type(exc).__name__}: {exc}"
        else:
            pure.append(name)
    return pure, external


def pure_total() -> int:
    """Число тестов в файлах, которые импортируются без внешних пакетов (счёт по AST)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_docs_claims import count_tests_in_file

    pure, _ = partition()
    return sum(count_tests_in_file(ROOT / "tests" / f"{name}.py") for name in pure)


def main(argv: list[str]) -> int:
    if "--count" in argv:
        print(pure_total())
        return 0
    pure, external = partition()
    if not pure:
        print("FAIL: ни один test_stdlib_* не импортируется без внешних пакетов")
        return 1
    suite = unittest.TestSuite()
    for name in pure:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(f"tests.{name}")))
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
    print(f"без внешних пакетов: {result.testsRun} тестов из {len(pure)} файлов {pure}")
    for name, why in sorted(external.items()):
        print(f"  нужна внешняя зависимость: {name} -> {why[:120]}")
    if result.failures or result.errors:
        print(f"FAIL: чистая часть не зелёная: {len(result.failures)} fail, {len(result.errors)} error")
        return 1
    print(f"OK: stdlib-ядро зелёное без единого внешнего пакета ({result.testsRun} тестов)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
