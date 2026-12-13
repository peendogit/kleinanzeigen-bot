#!/bin/bash
# Instalacija Kleinanzeigen bota: venv, biblioteke i cron
set -e
cd "$(dirname "$0")"
DIR="$(pwd)"
echo "== Python okruženje =="
python3 -m venv venv 2>/dev/null || { rm -rf venv; apt-get update -qq && apt-get install -y -qq python3-venv && python3 -m venv venv; }
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
echo "== Cron =="
( crontab -l 2>/dev/null | grep -v "$DIR" ;
  echo "* * * * * cd $DIR && venv/bin/python bot.py komande >> $DIR/log.txt 2>&1" ;
  echo "5 * * * * cd $DIR && venv/bin/python bot.py skeniraj >> $DIR/log.txt 2>&1" ) | crontab -
echo "Gotovo. Cron:"
crontab -l | grep "$DIR"
