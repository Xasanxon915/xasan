"""O'zbekiston yangiliklarini Telegram kanalga joylovchi bot.

Ishlatish:
    python bot.py news   # yangi xabarlarni kanalga joylaydi
    python bot.py poll   # haftalik so'rovnoma yuboradi

Kerakli o'zgaruvchilar: BOT_TOKEN, CHANNEL_ID (masalan @mening_kanalim)
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime

# ---------------- SOZLAMALAR ----------------
FEEDS = {
    "Kun.uz": "https://kun.uz/news/rss?lang=uz",
    "Gazeta.uz": "https://www.gazeta.uz/uz/rss/",
}
# Bu ruknlar kanalga chiqmaydi (faqat O'zbekiston yangiliklari uchun).
# Jahon yangiliklari ham kerak bo'lsa: SKIP_CATEGORIES = set()
SKIP_CATEGORIES = {"jahon", "dunyo", "dunyoda", "world"}
MAX_PER_RUN = 15      # bir ishga tushishda ko'pi bilan nechta xabar
FIRST_RUN_POSTS = 3   # birinchi marta nechta oxirgi xabar chiqsin
STATE_FILE = "seen.json"
KEEP_IDS = 2000

POLL_QUESTION = "Sizga qaysi yo'nalishdagi xabarlar qiziq?"
POLL_OPTIONS = [
    "Siyosat",
    "Iqtisodiyot va moliya",
    "Jamiyat",
    "Sport",
    "Texnologiya",
    "Ta'lim",
    "Salomatlik",
    "Ob-havo va ekologiya",
]
# Har bir post oxiridagi yozuv
FOOTER = "🔥 Eng tezkor xabarlar kanali 👇"
SUMMARY_LIMIT = 500
# --------------------------------------------

NEW_ALPHABET = {"Ö": "O‘", "ö": "o‘", "Ğ": "G‘", "ğ": "g‘",
                "Ş": "Sh", "ş": "sh", "Ç": "Ch", "ç": "ch"}


def modern(text):
    """Yangi alifbo harflarini odatdagilariga almashtiradi."""
    return text.translate(str.maketrans(NEW_ALPHABET))


def clean(text):
    """HTML teglarini olib tashlaydi va odatdagi lotin alifbosiga o'giradi."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return " ".join(modern(text).split())


def format_post(item, channel):
    summary = item["summary"]
    if len(summary) > SUMMARY_LIMIT:
        summary = summary[:SUMMARY_LIMIT].rsplit(" ", 1)[0] + "…"
    tags = "#Tezkor"
    tag = re.sub(r"\W+", "_", item["category"]).strip("_")
    if tag:
        tags += f" #{tag}"
    parts = [tags, f"🔥 <b>{html.escape(item['title'].upper())}</b>"]
    if summary:
        parts.append(html.escape(summary))
    parts.append(f"<a href=\"{html.escape(item['link'])}\">Batafsil — {item['source']}</a>")
    if channel.startswith("@"):
        parts.append(f"<b>{FOOTER}</b>\nhttps://t.me/{channel[1:]}")
    return "\n\n".join(parts)


def telegram(method, payload):
    token = os.environ["BOT_TOKEN"].strip()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            body = error.read().decode(errors="replace")
            if error.code == 429 and attempt < 2:  # Telegram: sekinroq yuboring
                wait = json.loads(body).get("parameters", {}).get("retry_after", 30)
                time.sleep(wait + 1)
                continue
            raise RuntimeError(f"Telegram xatosi {error.code}: {body}") from None


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (news-bot)"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def parse_feed(source, data):
    """RSS va Atom formatlarini o'qiydi."""
    items = []
    root = ET.fromstring(data.lstrip())
    for node in root.iter():
        if node.tag.split("}")[-1] not in ("item", "entry"):
            continue
        title, link, date, categories = "", "", 0.0, set()
        summary, category = "", ""
        for child in node:
            tag = child.tag.split("}")[-1]
            text = (child.text or "").strip()
            if tag == "title":
                title = text
            elif tag == "link" and child.get("rel", "alternate") == "alternate":
                link = text or child.get("href", "")
            elif tag in ("pubDate", "published", "updated") and not date:
                date = parse_date(text)
            elif tag == "category":
                name = text or child.get("term", "")
                categories.add(name.lower())
                category = category or clean(name)
            elif tag in ("description", "summary"):
                summary = clean(text)
        if title and link:
            items.append({"source": source, "title": modern(title), "link": link,
                          "summary": summary, "category": category,
                          "date": date, "skip": bool(categories & SKIP_CATEGORIES)})
    return items


def parse_date(text):
    for parser in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            return parser(text).timestamp()
        except (TypeError, ValueError):
            pass
    return 0.0


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return {"seen": [], "sources": []}


def save_state(state):
    state["seen"] = state["seen"][-KEEP_IDS:]
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=0)


def post_news():
    state = load_state()
    seen = set(state["seen"])
    queue, working = [], 0

    for source, url in FEEDS.items():
        try:
            items = parse_feed(source, fetch(url))
        except Exception as error:  # bitta manba ishlamasa, qolganlari davom etadi
            print(f"{source} o'qilmadi: {error}")
            continue
        working += 1
        new = sorted((i for i in items if i["link"] not in seen), key=lambda i: i["date"])
        wanted = [i for i in new if not i["skip"]]
        if source not in state["sources"]:
            # Yangi manba: eski xabarlar bilan kanalni to'ldirib yubormaymiz
            wanted = wanted[-FIRST_RUN_POSTS:]
            state["sources"].append(source)
        keep = {i["link"] for i in wanted}
        for item in new:
            if item["link"] not in keep:
                state["seen"].append(item["link"])
        queue.extend(wanted)

    if not working:
        sys.exit("Birorta ham manba o'qilmadi.")

    queue.sort(key=lambda i: i["date"])
    save_state(state)
    sent = 0
    for item in queue[:MAX_PER_RUN]:  # qolganlari keyingi safar chiqadi
        channel = os.environ["CHANNEL_ID"].strip()
        telegram("sendMessage", {
            "chat_id": channel,
            "text": format_post(item, channel),
            "parse_mode": "HTML",
            # katta rasm matn tepasida chiqadi
            "link_preview_options": {"url": item["link"], "prefer_large_media": True,
                                     "show_above_text": True},
        })
        state["seen"].append(item["link"])
        save_state(state)
        sent += 1
        time.sleep(3)
    print(f"Yuborildi: {sent}, navbatda qoldi: {len(queue) - sent}")


def send_poll():
    telegram("sendPoll", {
        "chat_id": os.environ["CHANNEL_ID"].strip(),
        "question": POLL_QUESTION,
        "options": [{"text": option} for option in POLL_OPTIONS],
        "is_anonymous": True,
        "allows_multiple_answers": True,
    })
    print("So'rovnoma yuborildi.")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "news"
    if command == "news":
        post_news()
    elif command == "poll":
        send_poll()
    else:
        sys.exit("Buyruq: news yoki poll")
