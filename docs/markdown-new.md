# markdown-new — Docs

## TL;DR

Команда: `python3 skills/markdown-new/scripts/markdown_new_fetch.py '<URL>'`
Методы: `--method auto` (по умолчанию), `ai`, `browser` (для SPA/JS-страниц)
Только публичные HTTPS без логина и без токенов/секретов в URL.
Сохранить в файл: добавить `--output /tmp/result.md`

## Установка

Installed in the repo: `skills/markdown-new/` (run the commands from the repo root). It is a plain
script run by its path, not a discoverable skill — the directory has no `SKILL.md`, so the
`.claude/skills -> ../skills` symlink does not make it a slash command. *History: earlier versions of this
doc said `~/.claude/skills/markdown-new/` — that path does not exist on this box.*

## Команда запуска

```
python3 skills/markdown-new/scripts/markdown_new_fetch.py '<URL>'
```

## Параметры

- `--method auto|ai|browser` — метод конвертации (auto по умолчанию)
- `--output <file>` — сохранить результат в файл
- `--deliver-md` — обернуть в теги <url>...</url>, удобно для длинного контента
- `--retain-images` — a plain on/off flag (no value): present = keep images (when they matter),
  absent = no images (default; right for summaries). *(Was documented as `--retain-images true|false`;
  the script's argparse has `action="store_true"`, so a trailing `true`/`false` makes argparse exit
  with «unrecognized arguments».)*
- `--timeout <sec>` — request timeout (default 45)
- `--api-url <url>` — endpoint (default `https://markdown.new/`)
- `--show-headers` — print response headers to stderr

## Примеры

Быстро прочитать статью:
```
python3 skills/markdown-new/scripts/markdown_new_fetch.py 'https://example.com/article'
```

Страница с JS (SPA):
```
python3 skills/markdown-new/scripts/markdown_new_fetch.py 'https://example.com' --method browser
```

Длинный документ, сохранить в файл:
```
python3 skills/markdown-new/scripts/markdown_new_fetch.py 'https://docs.example.com' --output /tmp/docs.md --deliver-md
```

## Типовые кейсы

- "Прочитай доку по X и объясни" → да
- "Статья / README на GitHub / публичная документация" → да
- "Личный кабинет / внутренний URL / 192.168.x.x" → нет (см. policy)
- "Ссылка с ?token= / ?signature=" → нет (см. policy)
- "Юридический текст, нужна точная формулировка" → нет (см. policy)
