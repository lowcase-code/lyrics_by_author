"""Offline audit of Lyrics by Author CSV reports. Never opens track files."""
import argparse
import csv
import json
import re
import stat
import sys
from collections import Counter, defaultdict
from pathlib import Path


REQUIRED = {"Номер", "Статус", "Найдено через", "Файл", "Примечания"}
SOURCES = {"LRCLIB", "Lirik", "Markdown", "Поиск"}
STATUSES = {"Сохранено": "saved", "Уже есть": "existing", "Не найдено": "unresolved"}
PATTERNS = {
    "dns": r"getaddrinfo|name resolution|name or service not known|nodename nor servname|\bdns\b",
    "anti_bot": r"ручн\w* проверк|captcha|challenge|anti[- ]?bot",
    "http_403": r"\b403\b|forbidden",
    "http_429": r"\b429\b|too many requests|пауза после ограничения запросов",
    "timeout": r"timed? ?out|тайм[- ]?аут|истекло время ожидания",
}
LABELS = {
    "invalid_id": "Некорректный ID в строке",
    "duplicate_id": "Повтор ID",
    "unknown_status": "Неизвестный статус",
    "unexpected_result": "Данные результата при статусе «Не найдено»",
    "unsafe_filename": "Недопустимое имя файла или ссылка",
    "filename_mismatch": "Номер или название не совпадает с именем TXT",
    "missing_file": "Файл отсутствует или недоступен",
    "empty_file": "Пустой файл",
}


def file_issue(folder, name):
    # Only one plain TXT filename. Reject Windows devices, streams and links too.
    if not name:
        return "missing_file"
    if (not name.lower().endswith(".txt") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.match(r"(?i)^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$) *\.", name)):
        return "unsafe_filename"
    try:
        info = (folder / name).lstat()
    except OSError:
        return "missing_file"
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return "unsafe_filename"
    if not info.st_size:
        return "empty_file"
    return None


def audit_report(path: Path) -> dict:
    path = Path(path)
    counts, sources, diagnostics = Counter(), Counter(), Counter()
    issues = defaultdict(set)
    seen, retry, manual = set(), set(), set()
    rows = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";", strict=True)
        fields = reader.fieldnames or []
        if not REQUIRED.issubset(fields) or len(set(fields)) != len(fields):
            raise ValueError("Invalid header")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("Invalid column count")
            rows += 1
            code, name = row["Номер"], row["Файл"]
            valid = bool(re.fullmatch(r"(?:[0-9]+(?:-v[0-9]+)?|check-[0-9]+)", code))
            if not valid:
                code = f"#{reader.line_num}"
                issues["invalid_id"].add(code)
            if code in seen:
                issues["duplicate_id"].add(code)
            seen.add(code)
            status = STATUSES.get(row["Статус"])
            if not status:
                issues["unknown_status"].add(code)
                continue
            counts[status] += 1
            source = row["Найдено через"]
            if status == "unresolved":
                if name or source or row.get("URL текста"):
                    issues["unexpected_result"].add(code)
                flags = {k for k, p in PATTERNS.items() if re.search(p, row["Примечания"], re.I)}
                diagnostics.update(flags)
                # Different providers may suggest different actions for one track.
                if valid and flags & {"dns", "http_429", "timeout"}:
                    retry.add(code)
                if valid and (not flags or flags & {"anti_bot", "http_403"}):
                    manual.add(code)
                continue
            sources[source if source in SOURCES else ("other" if source else "unknown")] += 1
            problem = file_issue(path.parent, name)
            if problem:
                issues[problem].add(code)
            if name and "Название" in row:
                title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", row["Название"])[:120].strip(" .")
                if name != f"{code} - {title}.txt":
                    issues["filename_mismatch"].add(code)
    return {
        "rows": rows, **{key: counts[key] for key in STATUSES.values()},
        "sources": dict(sources), "diagnostics": {k: diagnostics[k] for k in PATTERNS},
        "retry_ids": sorted(retry), "manual_ids": sorted(manual),
        "issues": {key: sorted(ids) for key, ids in issues.items()},
    }


def print_summary(index, result):
    print(f"Отчёт №{index}")
    if "error" in result:
        print(result["error"])
        return
    print("Строк {rows} · Сохранено {saved} · Уже есть {existing} · Не найдено {unresolved}".format(**result))
    print("Источники файлов", ", ".join(f"{k} {v}" for k, v in result["sources"].items()) or "—")
    print("Среди нерешённых строк (признаки могут пересекаться)")
    print("DNS {dns} · Антибот {anti_bot} · 403 {http_403} · 429 или пауза {http_429} · "
          "Тайм-аут {timeout}".format(**result["diagnostics"]))
    for key, label in [("retry_ids", "Повторить после устранения причины"), ("manual_ids", "Проверить вручную")]:
        print(label, ", ".join(result[key]) or "—")
    for key, codes in result["issues"].items():
        print(LABELS[key], ", ".join(codes))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Проверить отчёты и наличие TXT без сети и записи файлов.")
    parser.add_argument("reports", type=Path, nargs="+", metavar="report.csv")
    parser.add_argument("--json", action="store_true", help="Вывести массив в порядке входных файлов")
    args = parser.parse_args(argv)
    results, exit_code = [], 0
    for path in args.reports:
        try:
            result = audit_report(path)
            if result["issues"]:
                exit_code = max(exit_code, 1)
        except (OSError, ValueError, csv.Error):
            result = {"error": "Не удалось прочитать отчёт. Проверьте путь, UTF-8 и столбцы CSV."}
            exit_code = 2
        results.append(result)
        if not args.json:
            print_summary(len(results), result)
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
