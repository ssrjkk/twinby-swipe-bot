"""Сверка чисел про тесты в README с тем, что реально собирается в наборе.

Доки, которые врут про размер теста, хуже доков без цифр: читатель верит тексту, а CI
о расхождении молчит. Скрипт берёт фактические счётчики и сравнивает с обоими README;
при расхождении или пропавшем шаблоне падает, а не размыливает проверку.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Файл -> регулярка с тремя группами: (набор pytest, stdlib-набор, из них без внешних пакетов).
CLAIMS: list[tuple[str, re.Pattern[str]]] = [
    ("README.ru.md", re.compile(r"\*\*Тесты:\*\*\s+(\d+)\s+\(`pytest`\).*?из них\s+(\d+).*?(\d+) из них", re.S)),
    ("README.md", re.compile(r"suite \((\d+) tests\).*?(\d+) of them.*?(\d+) of those", re.S)),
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


def count_tests_in_file(path: Path) -> int:
    """Число тестов в файле по синтаксическому дереву, без импорта модуля.

    Discovery считает то же самое, но для этого ему нужно импортировать тест, а тест
    тянет Pillow/FastAPI. AST-подсчёт работает и в окружении без внешних пакетов, и в
    purity-проверке. Расхождение AST и discovery ловит отдельный pytest-тест.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    total = 0
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            total += 1
        elif isinstance(node, ast.ClassDef):
            total += sum(
                1
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test")
            )
    return total


def stdlib_total() -> int:
    return sum(count_tests_in_file(path) for path in sorted((ROOT / "tests").glob("test_stdlib_*.py")))


def purity_total() -> int:
    """Сколько stdlib-тестов проходит без единого внешнего пакета (считает другой скрипт)."""
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_stdlib_purity.py"), "--count"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"check_stdlib_purity.py завершился с {res.returncode}: {res.stderr[-300:]}")
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip().isdigit()]
    if not lines:
        raise RuntimeError(f"check_stdlib_purity.py не вернул число: {res.stdout[-300:]}")
    return int(lines[-1])


def main() -> int:
    try:
        real_pytest, real_stdlib, real_pure = pytest_total(), stdlib_total(), purity_total()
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
        claims = [int(match.group(i)) for i in (1, 2, 3)]
        for label, claim, real in zip(("pytest", "stdlib", "без внешних пакетов"), claims, (real_pytest, real_stdlib, real_pure)):
            if claim != real:
                problems.append(f"{name}: про {label} написано {claim}, на самом деле {real}")
    if problems:
        for line in problems:
            print(f"FAIL: {line}")
        return 1
    print(f"OK: pytest {real_pytest}, stdlib {real_stdlib}, без внешних пакетов {real_pure} — обоим README верим")
    return 0


if __name__ == "__main__":
    sys.exit(main())
