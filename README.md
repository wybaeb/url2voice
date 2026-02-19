# Перевод статьи в русский + озвучка в MP3

Скрипт: `translate_article_to_audio.py`

Что делает:
- скачивает и извлекает текст статьи по URL;
- переводит на русский;
- генерирует MP3 качественным бесплатным нейроголосом (`edge-tts`).

## Установка

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Запуск (для вашей ссылки)

```bash
python3 translate_article_to_audio.py "https://darioamodei.com/essay/machines-of-loving-grace"
```

Результаты по умолчанию:
- `output/machines-of-loving-grace.ru.txt`
- `output/machines-of-loving-grace.ru.mp3`

## Полезные опции

```bash
python3 translate_article_to_audio.py "<URL>" \
  --voice ru-RU-DmitryNeural \
  --rate +5% \
  --volume +10% \
  --pitch +0Hz \
  --tts-concurrency 4
```

Можно менять имя выходных файлов:

```bash
python3 translate_article_to_audio.py "<URL>" --basename amodei-essay
```

Если в вашей сети проблемы с SSL-сертификатами:

```bash
python3 translate_article_to_audio.py "<URL>" --insecure
```
