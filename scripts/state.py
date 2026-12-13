#!/usr/bin/env python3
"""Синхронизация накопительного состояния с веткой `data`.

GitHub Actions не переносит файлы из запуска в запуск, поэтому срезы
(`data/snapshots.jsonl`) живут в отдельной ветке `data`, а обновляет их
обычный `git commit && git push`. Отчёты коммитятся в текущую ветку.

Команды:

    restore  склонировать ветку `data` в `.state/` и скопировать оттуда
             файлы состояния в рабочее дерево;
    push     закоммитить указанные файлы и отправить их на сервер,
             повторяя попытку при гонке с параллельным запуском.

Аутентификация (в Actions задаётся сама):

    GITHUB_REPOSITORY  owner/repo
    GITHUB_TOKEN       secrets.GITHUB_TOKEN
    STATE_REMOTE       явный URL remote — для локальных прогонов

Примеры:

    python3 scripts/state.py restore --paths data/snapshots.jsonl
    python3 scripts/state.py push --branch data --paths data/snapshots.jsonl -m "chore(data): snapshot"
    python3 scripts/state.py push --branch main --paths reports -m "chore(report): latest [skip ci]"
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE = ROOT / ".state"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"

_TOKEN_RE = re.compile(r"https://[^@/\s]+@")


class StateError(RuntimeError):
    """Ошибка синхронизации состояния."""


def log(msg):
    print(f"state: {msg}", file=sys.stderr)


def redact(text):
    """Убрать токен из текста перед печатью в лог."""
    text = _TOKEN_RE.sub("https://***@", text or "")
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        secret = os.environ.get(name)
        if secret:
            text = text.replace(secret, "***")
    return text


def git(*args, cwd=None, check=True):
    """Вызвать git и вернуть результат; при check=True падать с понятной ошибкой."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise StateError(
            "git %s завершился с кодом %s:\n%s"
            % (" ".join(args), proc.returncode, redact(proc.stderr or proc.stdout))
        )
    return proc


def remote_url():
    """URL remote с токеном (Actions) либо origin (локальный прогон)."""
    explicit = os.environ.get("STATE_REMOTE")
    if explicit:
        return explicit
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if repo and token:
        return "https://x-access-token:%s@github.com/%s.git" % (token, repo)
    proc = git("remote", "get-url", "origin", check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    raise StateError(
        "не удалось определить remote: задайте STATE_REMOTE "
        "или GITHUB_REPOSITORY + GITHUB_TOKEN"
    )


def _branch_exists(url, branch):
    proc = git("ls-remote", "--exit-code", "--heads", url, branch, check=False)
    return proc.returncode == 0


def _copy_tree(src, dst):
    """Скопировать файл или каталог (без .git) поверх dst."""
    if src.is_dir():
        shutil.copytree(
            src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git")
        )
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _read_jsonl(path):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            obj = None
        key = obj.get("ts") if isinstance(obj, dict) else None
        rows.append((key if isinstance(key, str) else None, line))
    return rows


def merge_jsonl(src, dst):
    """Дописать в dst строки из src, которых там ещё нет (ключ — `ts`).

    Возвращает число добавленных строк. Сортировка по `ts` делает файл
    детерминированным, поэтому повторный push не создаёт лишних диффов.
    """
    existing = _read_jsonl(dst)
    seen = {key for key, _ in existing if key}
    rows = list(existing)
    added = 0
    for key, line in _read_jsonl(src):
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        rows.append((key, line))
        added += 1
    if added:
        rows.sort(key=lambda row: row[0] or "")
        dst.write_text("\n".join(line for _, line in rows) + "\n", encoding="utf-8")
    return added


def _commit(repo, message, paths=None):
    """Закоммитить изменения; вернуть True, если коммит создан."""
    add = ["add", "-A"] + (["--", *paths] if paths else [])
    git(*add, cwd=repo)
    if git("diff", "--cached", "--quiet", cwd=repo, check=False).returncode == 0:
        return False
    git(
        "-c", "user.name=" + BOT_NAME,
        "-c", "user.email=" + BOT_EMAIL,
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
        cwd=repo,
    )
    return True


def cmd_restore(paths):
    """Взять актуальные файлы состояния из ветки `data`."""
    url = remote_url()
    if STATE.exists():
        shutil.rmtree(STATE)
    if not _branch_exists(url, "data"):
        log("ветки data ещё нет — начинаем с пустого состояния")
        return 0
    git("clone", "--depth=1", "--branch", "data", "--single-branch", url, str(STATE))
    for rel in paths:
        src, dst = STATE / rel, ROOT / rel
        if not src.exists():
            log("%s в ветке data отсутствует — пропуск" % rel)
            continue
        _copy_tree(src, dst)
        if src.is_file():
            log("restore %s (%s байт)" % (rel, src.stat().st_size))
        else:
            log("restore %s/" % rel)
    return 0


def _ensure_state_repo():
    """Клон ветки `data` в .state (или пустой репозиторий, если ветки нет)."""
    if (STATE / ".git").exists():
        return
    url = remote_url()
    if STATE.exists():
        shutil.rmtree(STATE)
    if _branch_exists(url, "data"):
        git("clone", "--depth=1", "--branch", "data", "--single-branch", url, str(STATE))
    else:
        STATE.mkdir(parents=True)
        git("init", "-q", "-b", "data", cwd=STATE)
        git("remote", "add", "origin", url, cwd=STATE)
        log("ветки data нет — создаём её первым коммитом")


def _sync_files(paths):
    """Перенести свежие файлы из рабочего дерева в .state (jsonl — слиянием)."""
    for rel in paths:
        src, dst = ROOT / rel, STATE / rel
        if not src.exists():
            log("%s нет в рабочем дереве — пропуск" % rel)
            continue
        if src.is_file() and dst.suffix == ".jsonl" and dst.exists():
            added = merge_jsonl(src, dst)
            log("%s: добавлено строк %s" % (rel, added))
        elif src.is_dir():
            # каталог копируем целиком: отчёты — перезаписываемые файлы
            if dst.exists():
                shutil.rmtree(dst)
            _copy_tree(src, dst)
        else:
            _copy_tree(src, dst)


def _push_to_state_repo(branch, paths, message, attempts, delay):
    _ensure_state_repo()
    for attempt in range(1, attempts + 1):
        if git("fetch", "--depth=1", "origin", branch, cwd=STATE, check=False).returncode == 0:
            # Перечитать удалённое состояние: чужие срезы не должны потеряться.
            git("reset", "--hard", "FETCH_HEAD", cwd=STATE, check=False)
        _sync_files(paths)
        if not _commit(STATE, message):
            log("новых данных нет — коммит не нужен")
            return 0
        proc = git("push", "origin", "HEAD:%s" % branch, cwd=STATE, check=False)
        if proc.returncode == 0:
            log("ветка %s: push ок (попытка %s)" % (branch, attempt))
            return 0
        last = proc.stderr.strip().splitlines()
        log(
            "ветка %s: push не прошёл (попытка %s/%s) — %s"
            % (branch, attempt, attempts, redact(last[-1] if last else ""))
        )
        if attempt < attempts:
            time.sleep(delay * attempt)
    raise StateError(
        "не удалось отправить состояние в ветку %s за %s попыток" % (branch, attempts)
    )


def _stage(paths):
    """Скопировать результат работы (отчёты) во временный каталог."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="state-stage-"))
    for rel in paths:
        src = ROOT / rel
        if src.exists():
            _copy_tree(src, tmp / rel)
    return tmp


def _push_to_current(branch, paths, message, attempts, delay):
    """Отправить файлы в текущую ветку (reports → main), переживая гонки.

    Готовые файлы уводим во временный каталог, а на каждой повторной
    попытке заново накладываем их на свежий origin/<branch>.
    """
    stage = _stage(paths)
    try:
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                proc = git("fetch", "--depth=1", "origin", branch, cwd=ROOT, check=False)
                if proc.returncode == 0:
                    git("reset", "--hard", "FETCH_HEAD", cwd=ROOT, check=False)
                for rel in paths:
                    src = stage / rel
                    if src.exists():
                        dst = ROOT / rel
                        if dst.is_dir():
                            shutil.rmtree(dst, ignore_errors=True)
                        _copy_tree(src, dst)
            if not _commit(ROOT, message, paths):
                log("отчёт не изменился — коммит не нужен")
                return 0
            proc = git("push", "origin", "HEAD:%s" % branch, cwd=ROOT, check=False)
            if proc.returncode == 0:
                log("ветка %s: push ок (попытка %s)" % (branch, attempt))
                return 0
            last = proc.stderr.strip().splitlines()
            log(
                "ветка %s: push не прошёл (попытка %s/%s) — %s"
                % (branch, attempt, attempts, redact(last[-1] if last else ""))
            )
            if attempt < attempts:
                time.sleep(delay * attempt)
        raise StateError("не удалось отправить изменения в ветку %s" % branch)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def cmd_push(branch, paths, message, attempts=5, delay=5):
    if not paths:
        raise StateError("не указаны пути для сохранения (--paths)")
    if branch == "data":
        _push_to_state_repo(branch, paths, message, attempts, delay)
    else:
        _push_to_current(branch, paths, message, attempts, delay)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Синхронизация ветки data")
    sub = parser.add_subparsers(dest="command", required=True)

    p_restore = sub.add_parser("restore", help="забрать состояние из ветки data")
    p_restore.add_argument("--paths", nargs="+", default=["data/snapshots.jsonl"])

    p_push = sub.add_parser("push", help="закоммитить и отправить состояние")
    p_push.add_argument("--branch", default="data")
    p_push.add_argument("--paths", nargs="+", required=True)
    p_push.add_argument("-m", "--message", default="chore(data): update state")
    p_push.add_argument("--attempts", type=int, default=5)
    p_push.add_argument("--delay", type=float, default=5.0)

    args = parser.parse_args(argv)
    try:
        if args.command == "restore":
            return cmd_restore(args.paths)
        return cmd_push(args.branch, args.paths, args.message, args.attempts, args.delay)
    except StateError as exc:
        log("ошибка: %s" % redact(str(exc)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
