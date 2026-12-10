#!/bin/bash
# After every server boot: raise ONE turn of the main bot that checks all systems and reports to the
# owner by itself (owner, 09.12.2026: «когда ты запустишься, сам проверь все системы и сообщи мне»).
#
# Called once per boot from root's crontab (@reboot). It launches a durable job of the main bot whose
# command only gathers facts (below, --facts) after the model-free bootcheck has had its say; the
# job's FOLLOWUP is the real work - a turn in my live session, with the whole context, that checks
# and reports. The bootcheck message («N из M поднялось») still arrives on its own as the model-free
# safety net, in case I am the thing that did not come back.
#
# Off switch: comment out the @reboot line in `crontab -l` (marked «post-boot check turn»).
set +e
REPO=~/lil_worker
STATE=/var/lib/krevetka-bootcheck

if [ "$1" = "--facts" ]; then
  # wait for bootcheck's own post-boot verdict (it writes checked_boot_id when done), max 20 min
  bid=$(cat /proc/sys/kernel/random/boot_id)
  for _ in $(seq 1 120); do
    [ "$(cat $STATE/checked_boot_id 2>/dev/null)" = "$bid" ] && break
    sleep 10
  done
  echo "== boot";            uptime -s; uname -r
  echo "== bootcheck verdict (tail)"; tail -n 25 $STATE/check.log 2>/dev/null
  echo "== failed units";    systemctl --failed --no-legend --no-pager
  echo "== reboot still required"; [ -f /var/run/reboot-required ] && echo yes || echo no
  exit 0
fi

FOLLOWUP="Сервер только что перезагрузился (это автоматический ход после загрузки, владелец его не писал). \
Сам, без вопросов, проверь все системы Креветки и коротко доложи владельцу: \
1) все мои боты (main, twin, twin2, twin3, game, watch, secondmind) живы и на текущем коде - pid-файлы, время старта против mtime krevetka.py; \
2) Matrix-мост, survey-бот и прочие мои службы; \
3) Огма: postgres, upstream-collector, сайт upstreamlion.com, corpus-api, docker-контейнеры; \
4) вердикт bootcheck и упавшие юниты из вывода задачи; \
5) python3 tools/secwatch/secwatch.py --dry - сторож безопасности отвечает без ошибок (активных слежек с 09.12.2026 нет, заглушка уже снята - ничего не снимай). \
Если что-то не поднялось - назови прямо и почини, если это безопасно. Короткий итог списком, без воды."

exec python3 "$REPO/bot/job_ctl.py" launch \
  --cmd "bash $REPO/tools/bootcheck/post_boot_turn.sh --facts" \
  --label "Проверка после перезагрузки" --cwd "$REPO" --wake --followup "$FOLLOWUP"
