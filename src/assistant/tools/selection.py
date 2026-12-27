"""Which tool groups to advertise to the model for the current request.

Every tool spec costs prompt tokens on every request (60 tools are about
7k tokens), which matters on free tiers such as Groq (8000 tokens per
minute) and for speed. Core tools (time, calculator, web, memory, weather,
reminders) are always sent; other groups only when the recent conversation
is about them. Matching is by word stems, in Russian, English and Spanish; when it
misses, the model turns a group on with ``more_tools``.
"""
from __future__ import annotations

import re

GROUP_KEYWORDS: dict[str, tuple[str, ...]] = {
    "apps": ("прилож", "программ", "открой", "открыть", "запуст", "закрой", "закрыть", "окн", "сверн",
             "развер", "блокнот", "калькулятор", "проводник", "дискорд", "paint", "app", "window", "launch",
             "open", "close", "notepad", "minimi", "maximi", "фокус"),
    "browser": ("браузер", "chrome", "хром", "вкладк", "сайт", "страниц", "ссылк", "http", "www", "url",
                "гугл", "google", "загугл", "youtube", "ютуб", "browser", "tab", "веб"),
    "terminal": ("терминал", "bash", "баш", "консол", "команд", "shell", "git", "гит", "npm", "pip",
                 "выполни", "скрипт", "terminal", "command", "run "),
    "dev": ("проект", "код", "vs code", "vscode", "вскод", "тест", "git", "гит", "репозитор", "коммит",
            "ветк", "diff", "дифф", "функци", "класс", "модул", "баг", "ошибк", "claude", "клод",
            "расширен", "extension", "project", "code", "test", "repo", "commit", "branch", "refactor",
            "рефактор", "программир", "разработ", "сессию", "сессии"),
    "messaging": ("телеграм", "telegram", "сообщен", "напиши", "написать", "отправ", "чат", "переписк",
                  "перешли", "ответь ему", "ответь ей", "message", "send", "tg", "спроси", "передай", "скажи ему",
                  "скажи ей", "гс", "гск", "голосов", "войс", "кружо", "видеосообщ", "позвон", "звонок", "набери",
                  "зовут", "ник", "пришл", "скинь", "непрочитан", "прочитай", "ответь", "кружок", "видос"),
    "media": ("музык", "песн", "трек", "спотиф", "spotify", "громк", "тише", "громче", "звук", "пауз",
              "следующ", "предыдущ", "плейлист", "playlist", "лайк", "любимые", "включи", "поставь", "выключи",
              "music", "song", "volume", "mute"),
    "clipboard": ("скопир", "копир", "буфер", "вставь", "вставить", "clipboard", "copy", "paste"),
    "webchat": ("chatgpt", "чатгпт", "чат гпт", "чат gpt", "чат джипити", "джипити", "gpt", "гпт", "gemini",
                "джемини", "гемини", "claude.ai", "нейросет"),
    "system": ("заблокир", "блокир", "сон", "спящ", "усыпи", "гибернац", "выключи компьютер", "выключи комп",
               "выключи пк", "выруби", "перезагр", "ребут", "погаси экран", "выключи экран", "монитор",
               "не беспокоить", "беспокой", "тихий режим", "тишин", "lock", "sleep", "shutdown", "restart",
               "reboot", "отмени выключение"),
    "screen": ("на экране", "экран", "скриншот", "скрин", "что видишь", "screen",
               "screenshot", "что открыто", "в этом окне"),
    "monitor": ("процессор", "cpu", "памят", "оператив", "ram", "диск", "батаре", "заряд", "нагруз",
                "gpu", "видеокарт", "систем", "сеть", "интернет-скор", "процесс", "тормоз", "медлен",
                "температур", "uptime", "status", "состояни", "battery", "disk", "memory"),
}
GROUP_KEYWORDS["files"] = (
    "файл", "папк", "директор", "каталог", "документ", "загрузк", "скачан", "рабочем столе", "рабочий стол",
    "переимен", "перемест", "удали", "сохрани", "создай", "архив", "фото", "картинк", "видео", "найди", "запиши в",
    "pdf", "docx", "xlsx", "txt", "file", "folder", "directory", "document", "download", "rename", "delete")
GROUP_KEYWORDS["projects"] = (
    "проект", "план", "задач", "этап", "шаг", "решени", "project", "task", "plan", "step", "milestone")

GROUP_KEYWORDS["phone"] = (
    "телефон", "мобильн", "смартфон", "айфон", "iphone", "андроид", "android", "планшет", "localsend", "локалсенд",
    "sweech", "свич", "скинь", "перекинь", "перебрось", "phone", "по wi-fi", "по вайфай")
GROUP_KEYWORDS["powertoys"] = (
    "powertoys", "повертойс", "пипетк", "цвет", "линейк", "измерь", "зоны", "зону", "раскладк", "поверх", "закрепи",
    "открепи", "текст с экрана", "текст с картинки", "текст из", "картинк", "изображен", "распозна", "не засып", "не спи", "не давай", "не гас",
    "уменьши", "сожми", "размер картин", "размер фото", "конверт", "mp3", "mp4", "где курсор", "где мыш",
    "сочетани", "горячие клавиш", "color", "ruler", "resize", "convert", "awake")
GROUP_KEYWORDS["screen"] += ("помоги", "нажать", "нажми", "нажима", "клик", "щелкн", "тыкн", "кнопк", "сделай сам",
                             "сделай это", "за меня", "заполни", "галочк", "форму", "на этой странице",
                             "сними", "снимок", "запись", "запиши экран", "гиф", "gif", "sharex", "шарекс", "qr",
                             "куар", "закрепи")
GROUP_KEYWORDS["system"] += ("яркост", "ярче", "темнее", "потемн", "посветл", "светлее", "темная тема", "темную тему", "светлая тема", "светлую тему", "brightness",
                             "dark mode", "light mode", "ночной режим")

#: The same topics in Spanish: word beginnings without accents (the text loses them too).
_SPANISH: dict[str, tuple[str, ...]] = {
    "apps": ("aplicacion", "programa", "abre", "abrir", "abreme", "cierra", "cerrar", "ventana", "minimiza", "maximiza",
             "inicia", "ejecuta", "bloc de notas", "calculadora", "explorador"),
    "browser": ("navegador", "pestaña", "pagina", "sitio", "enlace", "busca en google", "la web"),
    "terminal": ("terminal", "consola", "comando", "script", "ejecuta"),
    "dev": ("proyecto", "codigo", "prueba", "repositorio", "rama", "funcion", "clase", "modulo", "error", "fallo",
            "extension", "programar", "refactoriz", "sesion"),
    "messaging": ("mensaje", "escribe", "escribir", "escribele", "envia", "enviar", "manda", "chat", "conversacion",
                  "reenvia", "responde", "contesta", "pregunta", "preguntale", "dile", "nota de voz", "audio",
                  "videomensaje", "llama", "llamada", "contacto", "se llama", "leer", "leeme", "no leido"),
    "media": ("musica", "cancion", "tema", "volumen", "sube el", "baja el", "mas alto", "mas bajo", "sonido", "pausa",
              "siguiente", "anterior", "lista de reproduccion", "me gusta", "pon ", "ponme", "silencia", "reproduce"),
    "clipboard": ("copia", "copiar", "portapapeles", "pega", "pegar"),
    "webchat": ("inteligencia artificial", "red neuronal"),
    "system": ("bloquea", "suspende", "suspender", "hiberna", "apaga", "apagar", "reinicia", "reiniciar",
               "no molest", "modo silencio", "brillo", "oscuro", "claro", "oscurece", "aclara", "pantalla"),
    "screen": ("ayudame", "pulsa", "clic", "boton", "hazlo", "por mi", "rellena", "casilla", "formulario", "pantalla", "captura", "pantallazo", "que ves", "graba", "grabacion", "en esta ventana"),
    "monitor": ("procesador", "memoria", "disco", "bateria", "carga", "tarjeta grafica", "sistema", "la red",
                "proceso", "lento", "va lento", "temperatura", "estado del"),
    "files": ("archivo", "fichero", "carpeta", "directorio", "documento", "descarga", "escritorio", "renombra", "mueve",
              "mover", "borra", "elimina", "guarda", "crea", "foto", "imagen", "video", "encuentra", "busca"),
    "projects": ("proyecto", "plan", "tarea", "etapa", "paso", "decision"),
    "phone": ("telefono", "movil", "tableta", "tablet", "pasame", "pasa al", "al telefono", "por wifi"),
    "powertoys": ("cuentagotas", "color", "regla", "mide", "medir", "zonas", "fija", "encima", "texto de", "texto en la",
                  "reconoce", "no se duerma", "no dejes", "no se apague", "reduce", "comprime", "convierte",
                  "tamaño de", "donde esta el raton", "donde esta el cursor", "atajo"),
}
for _group, _words in _SPANISH.items():
    GROUP_KEYWORDS[_group] = (*GROUP_KEYWORDS[_group], *_words)
_ACCENTS = str.maketrans("áéíóúü", "aeiouu")

#: Groups that are useless without another one.
IMPLIES: dict[str, tuple[str, ...]] = {"dev": ("files", "projects"), "terminal": ("files",), "phone": ("files",)}

#: One line per group for the model (``more_tools``).
GROUP_ABOUT: dict[str, str] = {
    "apps": "запуск и закрытие программ, окна",
    "browser": "Chrome, сайты, вкладки",
    "files": "файлы и папки",
    "terminal": "команды Git Bash",
    "dev": "VS Code, git, тесты, Claude Code",
    "projects": "проекты и планы задач",
    "messaging": "Telegram, контакты",
    "media": "музыка, громкость",
    "clipboard": "буфер обмена",
    "webchat": "ChatGPT, Gemini, Claude в браузере",
    "system": "питание, блокировка, яркость, тёмная тема, «не беспокоить»",
    "screen": "посмотреть на экран, подсказать, куда нажать, нажать самому, скриншоты, запись экрана",
    "phone": "файлы и текст на телефон и обратно по Wi-Fi (LocalSend, Sweech)",
    "powertoys": "пипетка, текст с экрана, линейка, окно поверх, зоны, не давать спать, размер картинок, mp3/mp4",
    "monitor": "процессор, память, диски, батарея",
}

#: Work for a strong model rather than a fast one.
HEAVY_GROUPS = frozenset({"dev", "terminal", "webchat", "projects"})
_WORD = re.compile(r"\w+", re.U)


def select_groups(context: str) -> set[str]:
    text = context.lower().replace("ё", "е").translate(_ACCENTS)
    chosen = set()
    for group, keys in GROUP_KEYWORDS.items():
        for key in keys:
            if " " in key or not key.isalnum():
                if key in text:
                    chosen.add(group)
                    break
            elif any(word.startswith(key) for word in _WORD.findall(text)):
                chosen.add(group)
                break
    return with_implied(chosen)


def with_implied(groups: set[str]) -> set[str]:
    return groups.union(*(IMPLIES.get(g, ()) for g in groups))
