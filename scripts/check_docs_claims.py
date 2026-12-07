"""Сверка чисел про тесты в README с тем, что реально собирается в наборе.

Доки, которые врут про размер теста, хуже доков без цифр: читатель верит тексту, а CI
о расхождении молчит. Скрипт берёт фактические счётчики и сравнивает с обоими README;
при расхождении или пропавшем шаблоне падает, а не размыливает проверку.
"""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Файл -> регулярка с двумя группами: (полный набор pytest, набор на stdlib).
CLAIMS: list[tuple[str, re.Pattern[str]]] = [
    ("README.ru.md", re.compile(r"\*\*Тесты:\*\*\s+(\d+)\s+\(`pytest`\).*?из них\s+(\d+)", re.S)),
    ("README.md", re.compile(r"suite \((\d+) tests\).*?(\d+) of them also run", re.S)),
]


def parse_collected(output: str) -> int | None:
    """Число собранных тестов из вывода `pytest --collect-only -q` (обе его формы)."""
    collected = re.search(r"(\d+) tests? collected", output)
    if collected:
        return int(collected.group(1))
    return len(re.findall(r"::\S+", output)) or None


def pytest_total() -> int:
    """Сколько тестов реально собирает pytest, включая параметризацию."""
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"pytest --collect-only завершился с {res.returncode}: {res.stderr[-400:]}")
    total = parse_collected(res.stdout)
    if total is None:
        raise RuntimeError(f"не удалось разобрать вывод сбора тестов: {res.stdout[-400:]}")
    return total


def stdlib_total() -> int:
    """Число тестов, которое реально находит `unittest discover` из корня репозитория.

    sys.path тут правится руками: скрипту стартовый каталог не подставляет, а без
    корня репозитория в пути модули с `import config` не загружаются и countTestCases()
    тихо возвращает меньше, чем запускается.
    """
    sys.path.insert(0, str(ROOT))
    try:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_stdlib_*.py")
    finally:
        if sys.path[0] == str(ROOT):
            sys.path.pop(0)
    broken = []

    def walk(node: unittest.TestSuite) -> None:
        for item in node:
            if isinstance(item, unittest.TestSuite):
                walk(item)
            elif type(item).__name__ == "_FailedTest":
                broken.append(str(item.id()))

    walk(suite)
    if broken:
        raise RuntimeError(f"discover() не смог импортировать тесты: {broken}")
    return suite.countTestCases()


def main() -> int:
    try:
        real_pytest, real_stdlib = pytest_total(), stdlib_total()
    except Exception as exc:  # не молчим: непонятная проверка хуже красной
        print(f"FAIL: {exc}")
        return 1
    problems: list[str] = []
    for name, pattern in CLAIMS:
        path = ROOT / name
        if not path.exists():
            problems.append(f"{name}: файл не найден")
            continue
        match = pattern.search(path.read_text(encoding="utf-8"))
        if not match:
            problems.append(f"{name}: пропал шаблон с числами тестов — обновите CLAIMS в {Path(__file__).name}")
            continue
        claim_pytest, claim_stdlib = int(match.group(1)), int(match.group(2))
        if claim_pytest != real_pytest:
            problems.append(f"{name}: заявлено {claim_pytest} тестов pytest, собирается {real_pytest}")
        if claim_stdlib != real_stdlib:
            problems.append(f"{name}: заявлено {claim_stdlib} stdlib-тестов, обнаружено {real_stdlib}")
    if problems:
        for line in problems:
            print(f"FAIL: {line}")
        return 1
    print(f"OK: pytest {real_pytest}, stdlib {real_stdlib} — обоим README верим")
    return 0


if __name__ == "__main__":
    sys.exit(main())
