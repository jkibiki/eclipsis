```bash
# ~5 minut pracy operatora; pobieranie modelu/pakietów i logowanie mogą trwać dłużej
# 1. Raspberry Pi OS 64-bit z pulpitem; terminal na Pi
uname -a
test "$(uname -m)" = aarch64
python3 -c 'import sys; assert sys.version_info >= (3, 11)'
sudo apt-get update
sudo apt-get install -y git curl ca-certificates python3 python3-venv python3-pip nano less chromium chromium-driver lsof tmux

# 2. Ollama — sprawdź instalator; q wychodzi z less
curl -fsSL https://ollama.com/install.sh -o /tmp/ollama-install.sh
less /tmp/ollama-install.sh
sh /tmp/ollama-install.sh
sudo systemctl enable --now ollama
ollama pull llama3.1:8b
ollama list

# 3. Świeży checkout
cd "$HOME"
git clone https://github.com/jakubskibicki/eclipsis.git
cd "$HOME/eclipsis"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
chmod 600 .env
mkdir -p "$HOME/.local/share/eclipsis-gemini"
chmod 700 "$HOME/.local/share/eclipsis-gemini"
printf 'GEMINI_PROFILE_DIR=%s\n' "$HOME/.local/share/eclipsis-gemini"

# 4. nano: token od @BotFather, ID od @userinfobot, ścieżka z printf
# Ustaw TELEGRAM_BOT_TOKEN i TELEGRAM_ALLOWED_USER_ID
# Ustaw GEMINI_PROFILE_DIR na wydrukowaną ścieżkę absolutną
# Ustaw GEMINI_HEADLESS=false i OLLAMA_TIMEOUT=300
# Pozostaw WEB_SEARCH_ENGINE=gemini, LOCAL_LLM_ENGINE=ollama, OLLAMA_MODEL=llama3.1:8b
# Zapisz Ctrl+O, Enter; wyjdź Ctrl+X
nano .env

# 5. Zaloguj się ręcznie, potem zamknij całe okno profilu
chromium --user-data-dir="$HOME/.local/share/eclipsis-gemini" https://gemini.google.com/app

# 6. Testy
curl --fail --show-error --max-time 300 http://localhost:11434/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"model":"llama3.1:8b","prompt":"Cześć","stream":false}'
pytest tests/test_llm_services.py tests/test_error_handling.py tests/test_telegram_bot.py -v

# 7. Bot — w prywatnym czacie wyślij /start i /ask Wyjaśnij dywersyfikację
# Zatrzymaj Ctrl+C; nie uruchamiaj równocześnie drugiego bota na tym tokenie
python telegram_bot.py

# 8. Opcjonalnie: uruchom ponownie w tmux w terminalu pulpitu
# Odłącz Ctrl+B, potem D; powrót: tmux attach-session -t eclipsis
tmux new-session -s eclipsis "cd \"$HOME/eclipsis\" && exec .venv/bin/python telegram_bot.py"
```
