# Kleinanzeigen bot – udarena auta

Svakih sat pretražuje Kleinanzeigen (Autos) po riječima: unfall, unfallwagen,
motorschaden, getriebeschaden, defekt, beschädigt, bastlerfahrzeug.
Šalje na Telegram samo NOVE oglase (Heute/Gestern), do zadate cijene i od zadatog godišta.

Komande u Telegramu: /status /cijena /godiste /rijeci /dodaj /obrisi /pauza /nastavi /skeniraj

Ručno:
- `venv/bin/python bot.py test unfall` – probna pretraga bez Telegrama
- `venv/bin/python bot.py skeniraj-odmah` – skeniranje odmah
- `tail -50 log.txt` – dnevnik

Brisanje: `crontab -e` (obriši 2 reda) i `rm -rf` folder.
