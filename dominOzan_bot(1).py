# ============================================================
# DOMINOZAN — PREMIUM TELEGRAM DOMINO BOT
# One-file implementation | pyTelegramBotAPI + Pillow + MongoDB
#
# Install:
#   pip install pyTelegramBotAPI pymongo pillow
#
# Environment:
#   BOT_TOKEN  = Telegram bot token (required)
#   MONGO_URI  = MongoDB Atlas URI (optional)
#   PORT       = health-check port (default: 8080)
#
# Telegram setup:
#   1. Enable Inline Mode for the bot with @BotFather.
#   2. Add the bot to your group and give it permission to send
#      messages, stickers and delete its own messages.
#   3. Players join with /domino. The creator starts the game.
#
# IMPORTANT:
#   - Every played domino and every hidden opponent hand marker
#     is sent as an actual WEBP Telegram sticker.
#   - The player's own hand is shown privately in Telegram's
#     inline-result picker; it is not published to the group.
#   - A player must use the inline picker in the same group.
# ============================================================

import os
import io
import re
import time
import random
import secrets
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telebot
from telebot import types
from PIL import Image, ImageDraw, ImageFont

try:
    from pymongo import MongoClient
except ImportError:
    MongoClient = None


# ============================================================
# 1. CONFIGURATION
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
MONGO_URI = os.getenv("MONGO_URI", "").strip()
PORT = int(os.getenv("PORT", "8080"))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required.")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML", threaded=True)
BOT_USERNAME = bot.get_me().username

# Dead Poets Society-inspired palette:
# forest green, oxblood/burgundy, parchment, antique gold.
C = {
    "forest": (25, 61, 50, 255),
    "forest_dark": (17, 43, 36, 255),
    "forest_light": (43, 83, 68, 255),
    "burgundy": (112, 43, 50, 255),
    "burgundy_dark": (73, 25, 33, 255),
    "cream": (233, 223, 197, 255),
    "cream_light": (247, 240, 222, 255),
    "gold": (190, 157, 91, 255),
    "gold_light": (222, 195, 137, 255),
    "ink": (35, 35, 30, 255),
    "muted": (173, 169, 151, 255),
    "blue": (41, 77, 114, 255),
    "blue_dark": (23, 48, 77, 255),
    "blue_light": (78, 119, 158, 255),
    "white": (255, 255, 255, 255),
}

game_lock = threading.RLock()
active_games = {}
user_game_index = {}  # user_id -> chat_id; one active table per player
mongo_client = None
users_col = None
groups_col = None


# ============================================================
# 2. HEALTH CHECK SERVER
# ============================================================

class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"DominOzan Bot is running."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


def run_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    print(f"Health server listening on {PORT}", flush=True)
    server.serve_forever()


# ============================================================
# 3. DATABASE
# ============================================================

def connect_database():
    global mongo_client, users_col, groups_col

    if not MONGO_URI:
        print("MONGO_URI not set; running without persistent statistics.", flush=True)
        return

    if MongoClient is None:
        print("pymongo is not installed; database disabled.", flush=True)
        return

    try:
        mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        mongo_client.admin.command("ping")
        db = mongo_client["dominozan_db"]
        users_col = db["users"]
        groups_col = db["groups"]
        users_col.create_index("user_id", unique=True)
        groups_col.create_index("chat_id", unique=True)
        print("MongoDB connection successful.", flush=True)
    except Exception as exc:
        users_col = None
        groups_col = None
        print(f"MongoDB connection failed: {exc}", flush=True)


def record_finished_game(chat_id, chat_title, players, winner_id, winner_points):
    """Record one completed game. Does nothing if MongoDB is disabled."""
    if users_col is None or groups_col is None:
        return

    try:
        for player in players:
            won = int(player["id"]) == int(winner_id)
            points = int(winner_points) if won else 0

            users_col.update_one(
                {"user_id": int(player["id"])},
                {
                    "$set": {"full_name": str(player["name"])},
                    "$inc": {
                        "score": points,
                        "wins": 1 if won else 0,
                        "games": 1,
                    },
                },
                upsert=True,
            )

        groups_col.update_one(
            {"chat_id": int(chat_id)},
            {
                "$set": {"title": str(chat_title or "Telegram group")},
                "$inc": {"games_played": 1},
            },
            upsert=True,
        )
    except Exception as exc:
        print(f"Statistics write failed: {exc}", flush=True)


# ============================================================
# 4. GENERAL HELPERS
# ============================================================

def normalize_text(value):
    if not value:
        return ""
    value = unicodedata.normalize("NFC", str(value))
    value = value.replace("İ", "i").replace("I", "ı")
    return value.casefold().replace("i\u0307", "i").strip()


def safe_html(value):
    value = str(value or "")
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def get_display_name(user):
    if not user:
        return "Oyunçu"
    name = " ".join(
        part for part in [user.first_name, user.last_name] if part
    ).strip()
    return name or (f"@{user.username}" if user.username else "Oyunçu")


def get_font(size, bold=False):
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def create_deck():
    # Standard double-six set: 28 unique tiles.
    deck = [(a, b) for a in range(7) for b in range(a, 7)]
    random.shuffle(deck)
    return deck


def hand_pip_sum(hand):
    return sum(a + b for a, b in hand)


def get_valid_moves(hand, board):
    if not board:
        return list(range(len(hand)))

    left_end = board[0][0]
    right_end = board[-1][1]
    return [
        index
        for index, (a, b) in enumerate(hand)
        if a in (left_end, right_end) or b in (left_end, right_end)
    ]


def player_index(game, user_id):
    for index, player in enumerate(game["players"]):
        if int(player["id"]) == int(user_id):
            return index
    return None


def get_current_player(game):
    return game["players"][game["turn_idx"]]


def game_is_current(chat_id, game_token):
    game = active_games.get(int(chat_id))
    return bool(game and game["token"] == str(game_token))


# ============================================================
# 5. STICKER ARTWORK — REAL TRANSPARENT WEBP STICKERS
# ============================================================

def pip_positions(value, x0, y0, half_w, half_h):
    """Return pip centers inside one half of a domino."""
    cx = x0 + half_w // 2
    cy = y0 + half_h // 2
    left = x0 + half_w // 4
    right = x0 + (half_w * 3) // 4
    top = y0 + half_h // 4
    bottom = y0 + (half_h * 3) // 4

    layouts = {
        0: [],
        1: [(cx, cy)],
        2: [(left, top), (right, bottom)],
        3: [(left, top), (cx, cy), (right, bottom)],
        4: [(left, top), (right, top), (left, bottom), (right, bottom)],
        5: [(left, top), (right, top), (cx, cy), (left, bottom), (right, bottom)],
        6: [
            (left, top), (right, top),
            (left, cy), (right, cy),
            (left, bottom), (right, bottom),
        ],
    }
    return layouts[value]


def make_tile_sticker(tile, rotate=False):
    """Create a 512x512 transparent WEBP sticker for a played domino."""
    a, b = tile
    if rotate:
        a, b = b, a

    im = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # Soft shadow and floating ivory tile.
    d.rounded_rectangle(
        (47, 169, 471, 365),
        radius=42,
        fill=(0, 0, 0, 75),
    )
    d.rounded_rectangle(
        (36, 151, 460, 347),
        radius=42,
        fill=C["cream"],
        outline=C["gold"],
        width=9,
    )
    d.rounded_rectangle(
        (48, 163, 448, 335),
        radius=31,
        outline=C["cream_light"],
        width=4,
    )

    # Center divider.
    d.line((248, 173, 248, 325), fill=C["gold"], width=7)

    half_w, half_h = 200, 152
    left_x, right_x, y0 = 48, 248, 173
    pip_color = C["forest_dark"]

    for value, x0 in [(a, left_x), (b, right_x)]:
        radius = 12
        for px, py in pip_positions(value, x0, y0, half_w, half_h):
            d.ellipse(
                (px - radius, py - radius, px + radius, py + radius),
                fill=pip_color,
            )

    # Small gold ornamental marks, keeping the tile clean.
    d.ellipse((238, 236, 258, 256), fill=C["gold"])
    d.ellipse((54, 169, 65, 180), fill=C["gold_light"])
    d.ellipse((431, 318, 442, 329), fill=C["gold_light"])

    out = io.BytesIO()
    out.name = f"domino_{a}_{b}.webp"
    im.save(out, format="WEBP", lossless=True, quality=100, method=6)
    out.seek(0)
    return out


def make_back_sticker():
    """Blue reverse-side sticker used to represent hidden rival tiles."""
    im = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    d.rounded_rectangle(
        (76, 113, 452, 399),
        radius=52,
        fill=(0, 0, 0, 65),
    )
    d.rounded_rectangle(
        (60, 93, 436, 379),
        radius=52,
        fill=C["blue"],
        outline=C["gold"],
        width=9,
    )
    d.rounded_rectangle(
        (78, 111, 418, 361),
        radius=40,
        outline=C["blue_light"],
        width=5,
    )

    # Classic double-six-inspired back pattern.
    d.line((248, 123, 248, 349), fill=C["gold"], width=5)
    for cx, cy in [(166, 180), (330, 180), (166, 292), (330, 292)]:
        d.ellipse((cx - 17, cy - 17, cx + 17, cy + 17), fill=C["cream"])
    d.ellipse((231, 220, 265, 254), fill=C["gold_light"])

    title_font = get_font(31, bold=True)
    d.text((248, 55), "DOMİNOZAN", font=title_font, fill=C["cream"], anchor="mm")

    out = io.BytesIO()
    out.name = "domino_blue_back.webp"
    im.save(out, format="WEBP", lossless=True, quality=100, method=6)
    out.seek(0)
    return out


def send_tile_sticker(chat_id, tile, caption=None):
    sticker = make_tile_sticker(tile)
    return bot.send_sticker(
        chat_id,
        sticker,
        caption=caption,
        parse_mode="HTML",
    )


def send_back_sticker(chat_id, player_name, count):
    sticker = make_back_sticker()
    caption = (
        f"🔵 <b>{safe_html(player_name)}</b>\n"
        f"Gizli daşlar: <b>{int(count)}</b>"
    )
    return bot.send_sticker(
        chat_id,
        sticker,
        caption=caption,
        parse_mode="HTML",
    )


# ============================================================
# 6. GAME STATUS / TURN DISPLAY
# ============================================================

def send_table_status(chat_id, game, prefix=None):
    players = game["players"]
    current = get_current_player(game) if game["status"] == "playing" else None

    lines = [
        "🍂 <b>DOMİNOZAN  |  KLASSİK MASA</b>",
        "<i>Dead Poets Society mood · Tea-house spirit</i>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    if prefix:
        lines.append(prefix)
        lines.append("")

    if current:
        lines.append(f"🎯 Növbə: <b>{safe_html(current['name'])}</b>")
    else:
        lines.append("🪑 Masa hazırlanır...")

    lines.append(f"🁣 Masadakı daşlar: <b>{len(game['board'])}</b>")
    lines.append(f"📦 Bazar: <b>{len(game['bazaar'])}</b>")
    lines.append("")
    lines.append("<b>OYUNÇULAR</b>")

    for index, player in enumerate(players):
        if current and index == game["turn_idx"]:
            marker = "🟡"
            state = " — <b>NÖVBƏSİDİR</b>"
        else:
            marker = "⚪"
            state = ""

        lines.append(
            f"{marker} {safe_html(player['name'])}"
            f" · <b>{len(player['hand'])}</b> daş{state}"
        )

    lines.append("")
    lines.append("<i>Hər daş öz stikerində. Hər gediş masada.</i>")

    return bot.send_message(chat_id, "\n".join(lines))


def send_turn_prompt(chat_id):
    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "playing":
            return
        current = get_current_player(game)
        current_id = current["id"]
        token = game["token"]
        opponents = [
            dict(p) for p in game["players"]
            if int(p["id"]) != int(current_id)
        ]
        snapshot = {
            "players": [dict(p) for p in game["players"]],
            "turn_idx": game["turn_idx"],
            "board": list(game["board"]),
            "bazaar": list(game["bazaar"]),
            "status": game["status"],
        }

    send_table_status(
        chat_id,
        snapshot,
        prefix=f"⏳ İndi <b>{safe_html(current['name'])}</b> oynayır.",
    )

    # Each opponent is represented by a blue-backed sticker.
    for opponent in opponents:
        try:
            send_back_sticker(chat_id, opponent["name"], len(opponent["hand"]))
        except Exception as exc:
            print(f"Could not send blue back sticker: {exc}", flush=True)

    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton(
            "🀄 Daşlarımı göstər",
            switch_inline_query_current_chat="",
        )
    )
    markup.add(
        types.InlineKeyboardButton(
            "📊 Oyun statistikası",
            callback_data=f"table_stats:{token}",
        )
    )

    bot.send_message(
        chat_id,
        f"🎩 <b>{safe_html(current['name'])}</b>, növbə sizindir.\n"
        "Daş seçmək üçün aşağıdakı düyməyə toxunun.",
        reply_markup=markup,
    )


# ============================================================
# 7. GAME FINISHING AND SCORING
# ============================================================

def finish_game(chat_id, reason):
    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "playing":
            return

        players = game["players"]
        # Normal finish: a player emptied their hand.
        empty_players = [p for p in players if len(p["hand"]) == 0]

        if empty_players:
            winner = empty_players[0]
            finish_reason = reason or "Bütün daşlarını bitirdi."
        else:
            # Blocked game: lowest pip total wins.
            winner = min(players, key=lambda p: hand_pip_sum(p["hand"]))
            finish_reason = "Masa bağlandı; ən az xal qalan oyunçu qalib oldu."

        winner_id = winner["id"]
        points = sum(
            hand_pip_sum(p["hand"])
            for p in players
            if int(p["id"]) != int(winner_id)
        )

        chat_title = game.get("chat_title", "Qrup")
        players_snapshot = [dict(p) for p in players]

        del active_games[chat_id]
        for player in players_snapshot:
            if user_game_index.get(int(player["id"])) == chat_id:
                user_game_index.pop(int(player["id"]), None)

    record_finished_game(
        chat_id,
        chat_title,
        players_snapshot,
        winner_id,
        points,
    )

    lines = [
        "🏆 <b>DOMİNOZAN — OYUN BAŞA ÇATDI</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"👑 Qalib: <b>{safe_html(winner['name'])}</b>",
        f"✨ Səbəb: {safe_html(finish_reason)}",
        f"🎖 Qazanılan xal: <b>{points}</b>",
        "",
        "<b>Yekun daş xalları</b>",
    ]

    for player in players_snapshot:
        lines.append(
            f"• {safe_html(player['name'])}: "
            f"<b>{hand_pip_sum(player['hand'])}</b> xal"
        )

    lines.append("")
    lines.append("Yeni masa açmaq üçün /domino yazın. 🍵")

    bot.send_message(chat_id, "\n".join(lines))


# ============================================================
# 8. CORE MOVE LOGIC
# ============================================================

def advance_turn(game):
    game["turn_idx"] = (game["turn_idx"] + 1) % len(game["players"])


def apply_tile_move(chat_id, user_id, tile_index, token):
    """Validate and apply a move atomically."""
    played_tile = None
    player_name = None
    game_finished = False

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["token"] != token or game["status"] != "playing":
            return False, "Bu oyun artıq aktiv deyil."

        current = get_current_player(game)
        if int(current["id"]) != int(user_id):
            return False, "Hazırda sizin növbəniz deyil."

        if tile_index < 0 or tile_index >= len(current["hand"]):
            return False, "Bu daş artıq əlinizdə yoxdur."

        valid = get_valid_moves(current["hand"], game["board"])
        if tile_index not in valid:
            return False, "Bu daş masanın açıq ucuna uyğun gəlmir."

        a, b = current["hand"][tile_index]
        player_name = current["name"]

        if not game["board"]:
            placed = (a, b)
        else:
            left_end = game["board"][0][0]
            right_end = game["board"][-1][1]

            # Prefer matching the right end; otherwise match left.
            if a == right_end:
                placed = (a, b)
                game["board"].append(placed)
            elif b == right_end:
                placed = (b, a)
                game["board"].append(placed)
            elif b == left_end:
                placed = (a, b)
                game["board"].insert(0, placed)
            elif a == left_end:
                placed = (b, a)
                game["board"].insert(0, placed)
            else:
                return False, "Daş artıq masaya uyğun deyil."
        if not game["board"]:
            game["board"].append(placed)

        # First tile is appended above; all later placements were handled.
        current["hand"].pop(tile_index)
        game["pass_count"] = 0
        played_tile = placed

        if len(current["hand"]) == 0:
            game_finished = True
        else:
            advance_turn(game)

    try:
        send_tile_sticker(
            chat_id,
            played_tile,
            caption=f"🀄 <b>{safe_html(player_name)}</b> gediş etdi.",
        )
    except Exception as exc:
        print(f"Sticker send failed: {exc}", flush=True)

    if game_finished:
        finish_game(chat_id, "Oyunçu əlindəki bütün daşları bitirdi.")
    else:
        send_turn_prompt(chat_id)

    return True, "Gediş qəbul edildi."


def draw_from_bazaar(chat_id, user_id, token):
    drawn = None
    player_name = None
    next_action = "prompt"

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["token"] != token or game["status"] != "playing":
            return False, "Bu oyun artıq aktiv deyil."

        current = get_current_player(game)
        if int(current["id"]) != int(user_id):
            return False, "Hazırda sizin növbəniz deyil."

        if get_valid_moves(current["hand"], game["board"]):
            return False, "Əlinizdə oynana bilən daş var."

        if not game["bazaar"]:
            return False, "Bazar boşdur. Pas keçməlisiniz."

        drawn = game["bazaar"].pop()
        current["hand"].append(drawn)
        player_name = current["name"]

        if get_valid_moves(current["hand"], game["board"]):
            next_action = "prompt"
        elif game["bazaar"]:
            next_action = "draw_again"
        else:
            next_action = "pass"

    # Keep the actual tile private: only the player sees its values in
    # the inline picker. The group sees a blue back/count update next turn.
    bot.send_message(
        chat_id,
        f"📥 <b>{safe_html(player_name)}</b> bazardan bir daş götürdü.",
    )

    if next_action == "prompt":
        send_turn_prompt(chat_id)
    elif next_action == "draw_again":
        bot.send_message(
            chat_id,
            f"🔎 <b>{safe_html(player_name)}</b>, uyğun daş tapılmadı. "
            "Bazardan yenə daş götürə bilərsiniz.",
        )
        send_turn_prompt(chat_id)
    elif next_action == "pass":
        bot.send_message(
            chat_id,
            f"📭 <b>{safe_html(player_name)}</b> üçün uyğun daş yoxdur. Pas keçməlidir.",
        )
        send_turn_prompt(chat_id)

    return True, "Daş götürüldü."


def pass_turn(chat_id, user_id, token):
    blocked = False
    player_name = None

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["token"] != token or game["status"] != "playing":
            return False, "Bu oyun artıq aktiv deyil."

        current = get_current_player(game)
        if int(current["id"]) != int(user_id):
            return False, "Hazırda sizin növbəniz deyil."

        if get_valid_moves(current["hand"], game["board"]):
            return False, "Əlinizdə oynana bilən daş var."

        if game["bazaar"]:
            return False, "Bazar boş deyil; əvvəlcə daş götürün."

        player_name = current["name"]
        game["pass_count"] += 1
        advance_turn(game)
        blocked = game["pass_count"] >= len(game["players"])

    bot.send_message(
        chat_id,
        f"⏭ <b>{safe_html(player_name)}</b> pas keçdi.",
    )

    if blocked:
        finish_game(chat_id, "Bütün oyunçular ardıcıl pas keçdi.")
    else:
        send_turn_prompt(chat_id)

    return True, "Pas qəbul edildi."


# ============================================================
# 9. COMMANDS
# ============================================================

@bot.message_handler(commands=["start", "help"])
def command_start(message):
    text = (
        "🍂 <b>DOMİNOZAN</b>\n"
        "<i>Klassik domino. Köhnə çayxana ruhu.</i>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🎲 /domino — Yeni masa aç\n"
        "🛑 /dayan — Aktiv oyunu dayandır\n"
        "👤 /men — Şəxsi statistika\n"
        "🏆 /xal — Qrup liderləri\n"
        "🌍 /qlobal — Qlobal Top 10\n"
        "🏡 /qruplar — Ən aktiv qruplar\n\n"
        "Daş seçimi inline rejimdə aparılır. "
        "Botun Inline Mode funksiyası aktiv olmalıdır."
    )
    bot.reply_to(message, text)


@bot.message_handler(commands=["domino"])
def command_domino(message):
    if message.chat.type == "private":
        bot.reply_to(
            message,
            "🍵 Domino yalnız qrup masasında oynanılır. "
            "Məni bir Telegram qrupuna əlavə edin.",
        )
        return

    if not message.from_user:
        bot.reply_to(message, "Anonim admin hesabı ilə masa açmaq mümkün deyil.")
        return

    chat_id = message.chat.id
    user_id = message.from_user.id
    name = get_display_name(message.from_user)

    with game_lock:
        if chat_id in active_games:
            bot.reply_to(
                message,
                "⚠️ Bu qrupda artıq aktiv masa var. "
                "Oyunu bitirmək üçün /dayan yazın.",
            )
            return

        if user_id in user_game_index:
            other_chat = user_game_index[user_id]
            if other_chat in active_games:
                bot.reply_to(
                    message,
                    "⚠️ Siz artıq başqa bir qrupda aktiv domino masasındasınız. "
                    "Əvvəlcə həmin oyunu tamamlayın.",
                )
                return
            user_game_index.pop(user_id, None)

        token = secrets.token_hex(5)
        active_games[chat_id] = {
            "token": token,
            "status": "lobby",
            "creator_id": user_id,
            "chat_title": message.chat.title or "Qrup",
            "players": [{"id": user_id, "name": name, "hand": []}],
            "bazaar": [],
            "board": [],
            "turn_idx": 0,
            "pass_count": 0,
            "created_at": time.time(),
        }
        user_game_index[user_id] = chat_id

    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton(
            "🀄 Masaya qoşul",
            callback_data=f"join:{token}",
        ),
        types.InlineKeyboardButton(
            "👑 Oyunu başlat",
            callback_data=f"start:{token}",
        ),
    )

    bot.send_message(
        chat_id,
        "🍂 <b>DOMİNOZAN MASASI AÇILDI</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👑 Masa sahibi: <b>{safe_html(name)}</b>\n"
        "👥 Oyunçular: <b>1 / 4</b>\n\n"
        "<i>Bir stul çəkin, çayınızı götürün. Masaya xoş gəldiniz.</i>",
        reply_markup=markup,
    )


@bot.message_handler(commands=["dayan"])
def command_stop(message):
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None

    with game_lock:
        game = active_games.get(chat_id)
        if not game:
            bot.reply_to(message, "ℹ️ Bu qrupda aktiv oyun yoxdur.")
            return
        creator_id = int(game["creator_id"])

    # Only the table creator or a group administrator can close the table.
    allowed = user_id is not None and int(user_id) == creator_id
    if not allowed and user_id is not None:
        try:
            member = bot.get_chat_member(chat_id, user_id)
            allowed = member.status in ("administrator", "creator")
        except Exception:
            allowed = False

    if not allowed:
        bot.reply_to(message, "⛔ Masanı yalnız onu açan şəxs və ya qrup admini bağlaya bilər.")
        return

    with game_lock:
        game = active_games.pop(chat_id, None)
        if game:
            for player in game["players"]:
                if user_game_index.get(int(player["id"])) == chat_id:
                    user_game_index.pop(int(player["id"]), None)

    if game:
        bot.reply_to(message, "🛑 Masa bağlandı. Yeni oyun üçün /domino yazın.")
    else:
        bot.reply_to(message, "ℹ️ Bu qrupda aktiv oyun yoxdur.")


@bot.message_handler(commands=["men"])
def command_me(message):
    if not message.from_user:
        bot.reply_to(message, "İstifadəçi məlumatı oxunmadı.")
        return
    if users_col is None:
        bot.reply_to(message, "⚠️ Statistika bazası qoşulmayıb.")
        return

    try:
        doc = users_col.find_one({"user_id": int(message.from_user.id)}) or {}
        wins = int(doc.get("wins", 0))
        games = int(doc.get("games", 0))
        score = int(doc.get("score", 0))
        rate = round((wins / games) * 100, 1) if games else 0

        bot.reply_to(
            message,
            "📜 <b>OYUNÇU KARTI</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {safe_html(get_display_name(message.from_user))}\n"
            f"🏆 Qələbə: <b>{wins}</b>\n"
            f"🎲 Oyun: <b>{games}</b>\n"
            f"✨ Xal: <b>{score}</b>\n"
            f"📈 Qələbə faizi: <b>{rate}%</b>",
        )
    except Exception as exc:
        print(f"/men failed: {exc}", flush=True)
        bot.reply_to(message, "Statistika oxunarkən xəta baş verdi.")


@bot.message_handler(commands=["xal", "qlobal"])
def command_leaderboard(message):
    if users_col is None:
        bot.reply_to(message, "⚠️ Statistika bazası qoşulmayıb.")
        return

    try:
        top = list(users_col.find().sort(
            [("score", -1), ("wins", -1)]
        ).limit(10))

        if not top:
            bot.reply_to(message, "📊 Hələ nəticə qeydə alınmayıb.")
            return

        lines = [
            "🏆 <b>DOMİNOZAN — QLOBAL LİDERLƏR</b>",
            "━━━━━━━━━━━━━━━━━━━━",
        ]
        medals = ["🥇", "🥈", "🥉"]

        for index, user in enumerate(top, 1):
            prefix = medals[index - 1] if index <= 3 else f"<b>{index}.</b>"
            name = safe_html(user.get("full_name", "Oyunçu"))
            score = int(user.get("score", 0))
            wins = int(user.get("wins", 0))
            lines.append(f"{prefix} {name} — <b>{score}</b> xal · {wins} qələbə")

        bot.reply_to(message, "\n".join(lines))
    except Exception as exc:
        print(f"Leaderboard failed: {exc}", flush=True)
        bot.reply_to(message, "Liderlər cədvəli yüklənmədi.")


@bot.message_handler(commands=["qruplar"])
def command_groups(message):
    if groups_col is None:
        bot.reply_to(message, "⚠️ Statistika bazası qoşulmayıb.")
        return

    try:
        top = list(groups_col.find().sort("games_played", -1).limit(10))
        if not top:
            bot.reply_to(message, "📊 Hələ qrup statistikası yoxdur.")
            return

        lines = [
            "🏡 <b>ƏN AKTİV DOMİNOZAN MASALARI</b>",
            "━━━━━━━━━━━━━━━━━━━━",
        ]
        for index, group in enumerate(top, 1):
            title = safe_html(group.get("title", "Qrup"))
            games = int(group.get("games_played", 0))
            lines.append(f"<b>{index}.</b> {title} — {games} oyun")

        bot.reply_to(message, "\n".join(lines))
    except Exception as exc:
        print(f"Groups leaderboard failed: {exc}", flush=True)
        bot.reply_to(message, "Qruplar siyahısı yüklənmədi.")


# ============================================================
# 10. LOBBY CALLBACKS
# ============================================================

@bot.callback_query_handler(
    func=lambda call: call.data and (
        call.data.startswith("join:")
        or call.data.startswith("start:")
        or call.data.startswith("table_stats:")
    )
)
def handle_lobby_callbacks(call):
    try:
        action, token = call.data.split(":", 1)
    except ValueError:
        bot.answer_callback_query(call.id, "Yanlış sorğu.")
        return

    chat_id = call.message.chat.id
    user_id = call.from_user.id
    name = get_display_name(call.from_user)

    if action == "table_stats":
        with game_lock:
            game = active_games.get(chat_id)
            if not game or game["token"] != token:
                bot.answer_callback_query(call.id, "Bu masa artıq aktiv deyil.")
                return
            players = [dict(p) for p in game["players"]]
            bazaar = len(game["bazaar"])
            board_count = len(game["board"])

        lines = [
            "📊 <b>MASA STATİSTİKASI</b>",
            f"🁣 Masadakı daş: <b>{board_count}</b>",
            f"📦 Bazar: <b>{bazaar}</b>",
            "",
        ]
        for player in players:
            lines.append(
                f"• {safe_html(player['name'])}: "
                f"{len(player['hand'])} daş"
            )
        bot.answer_callback_query(call.id, "Statistika hazırdır.")
        bot.send_message(chat_id, "\n".join(lines))
        return

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["token"] != token or game["status"] != "lobby":
            bot.answer_callback_query(
                call.id,
                "Bu masa artıq aktiv deyil.",
                show_alert=True,
            )
            return

        if action == "join":
            if player_index(game, user_id) is not None:
                bot.answer_callback_query(call.id, "Siz artıq masadasınız.")
                return

            if user_id in user_game_index and user_game_index[user_id] in active_games:
                bot.answer_callback_query(
                    call.id,
                    "Siz başqa aktiv masadasınız.",
                    show_alert=True,
                )
                return

            if len(game["players"]) >= 4:
                bot.answer_callback_query(
                    call.id,
                    "Masa doludur — maksimum 4 oyunçu.",
                    show_alert=True,
                )
                return

            game["players"].append({"id": user_id, "name": name, "hand": []})
            user_game_index[user_id] = chat_id
            count = len(game["players"])
            bot.answer_callback_query(call.id, "Masaya xoş gəldiniz!")
            bot.send_message(
                chat_id,
                f"🪑 <b>{safe_html(name)}</b> masaya əyləşdi. "
                f"(<b>{count}/4</b>)",
            )
            return

        if action == "start":
            if int(game["creator_id"]) != int(user_id):
                bot.answer_callback_query(
                    call.id,
                    "Oyunu yalnız masa sahibi başlada bilər.",
                    show_alert=True,
                )
                return

            if len(game["players"]) < 2:
                bot.answer_callback_query(
                    call.id,
                    "Başlamaq üçün ən azı 2 oyunçu lazımdır.",
                    show_alert=True,
                )
                return

            deck = create_deck()
            for player in game["players"]:
                player["hand"] = [deck.pop() for _ in range(7)]

            game["bazaar"] = deck
            game["board"] = []
            game["turn_idx"] = 0
            game["pass_count"] = 0
            game["status"] = "playing"

    bot.answer_callback_query(call.id, "Oyun başladı!")
    try:
        bot.edit_message_reply_markup(
            chat_id,
            call.message.message_id,
            reply_markup=None,
        )
    except Exception:
        pass

    bot.send_message(
        chat_id,
        "🔔 <b>Daşlar paylandı!</b>\n"
        "🍵 Çaylar süzüldü. İlk gediş masa sahibinindir.",
    )
    send_turn_prompt(chat_id)


# ============================================================
# 11. INLINE HAND PICKER
# ============================================================

@bot.inline_handler(func=lambda query: True)
def handle_inline_tiles(inline_query):
    user_id = inline_query.from_user.id
    results = []

    with game_lock:
        chat_id = user_game_index.get(user_id)
        game = active_games.get(chat_id) if chat_id is not None else None

        if (
            not game
            or game["status"] != "playing"
            or player_index(game, user_id) is None
        ):
            results.append(
                types.InlineQueryResultArticle(
                    id="no_active_game",
                    title="Aktiv oyununuz tapılmadı",
                    description="Qrupda /domino yazıb masaya qoşulun.",
                    input_message_content=types.InputTextMessageContent(
                        "🍂 Domino oynamaq üçün qrupda /domino yazın."
                    ),
                )
            )
            bot.answer_inline_query(
                inline_query.id,
                results,
                cache_time=0,
                is_personal=True,
            )
            return

        token = game["token"]
        current = get_current_player(game)
        is_turn = int(current["id"]) == int(user_id)
        p_index = player_index(game, user_id)
        player = game["players"][p_index]
        hand = list(player["hand"])
        valid = get_valid_moves(hand, game["board"]) if is_turn else []

        if not is_turn:
            results.append(
                types.InlineQueryResultArticle(
                    id="not_your_turn",
                    title="⏳ Hələ sizin növbəniz deyil",
                    description=f"Növbə: {current['name']}",
                    input_message_content=types.InputTextMessageContent(
                        "⏳ Hələ sizin növbəniz deyil."
                    ),
                )
            )
        else:
            for index, (a, b) in enumerate(hand):
                can_play = index in valid
                icon = "🟢" if can_play else "🔒"
                title = f"{icon}  [{a} | {b}]"
                if can_play:
                    description = "Bu daşı masaya qoy"
                    payload = f"DZ_MOVE|{chat_id}|{token}|{index}"
                else:
                    description = "Masadakı açıq uclara uyğun deyil"
                    payload = f"DZ_INVALID|{chat_id}|{token}"

                results.append(
                    types.InlineQueryResultArticle(
                        id=f"tile_{token}_{index}",
                        title=title,
                        description=description,
                        input_message_content=types.InputTextMessageContent(
                            payload
                        ),
                    )
                )

            if not valid:
                if game["bazaar"]:
                    results.insert(
                        0,
                        types.InlineQueryResultArticle(
                            id=f"draw_{token}",
                            title="📥 Bazardan daş götür",
                            description=f"Bazarda {len(game['bazaar'])} daş qalıb",
                            input_message_content=types.InputTextMessageContent(
                                f"DZ_DRAW|{chat_id}|{token}"
                            ),
                        ),
                    )
                else:
                    results.insert(
                        0,
                        types.InlineQueryResultArticle(
                            id=f"pass_{token}",
                            title="⏭ Pas keç",
                            description="Bazar boşdur və oynana bilən daş yoxdur",
                            input_message_content=types.InputTextMessageContent(
                                f"DZ_PASS|{chat_id}|{token}"
                            ),
                        ),
                    )

    bot.answer_inline_query(
        inline_query.id,
        results,
        cache_time=0,
        is_personal=True,
    )


# ============================================================
# 12. INLINE RESULT MESSAGE PROCESSOR
# ============================================================

MOVE_RE = re.compile(r"^DZ_MOVE\|(-?\d+)\|([a-f0-9]+)\|(\d+)$")
DRAW_RE = re.compile(r"^DZ_DRAW\|(-?\d+)\|([a-f0-9]+)$")
PASS_RE = re.compile(r"^DZ_PASS\|(-?\d+)\|([a-f0-9]+)$")
INVALID_RE = re.compile(r"^DZ_INVALID\|(-?\d+)\|([a-f0-9]+)$")


@bot.message_handler(
    func=lambda message: bool(
        message.text and message.text.startswith("DZ_")
    ),
    content_types=["text"],
)
def process_inline_action(message):
    if not message.from_user:
        return

    text = message.text.strip()
    user_id = message.from_user.id

    # Remove the temporary inline-result text from the group.
    try:
        bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    match = MOVE_RE.match(text)
    if match:
        chat_id, token, index = int(match.group(1)), match.group(2), int(match.group(3))
        if chat_id != message.chat.id:
            return
        ok, response = apply_tile_move(chat_id, user_id, index, token)
        if not ok:
            bot.send_message(message.chat.id, f"⚠️ {safe_html(response)}")
        return

    match = DRAW_RE.match(text)
    if match:
        chat_id, token = int(match.group(1)), match.group(2)
        if chat_id != message.chat.id:
            return
        ok, response = draw_from_bazaar(chat_id, user_id, token)
        if not ok:
            bot.send_message(message.chat.id, f"⚠️ {safe_html(response)}")
        return

    match = PASS_RE.match(text)
    if match:
        chat_id, token = int(match.group(1)), match.group(2)
        if chat_id != message.chat.id:
            return
        ok, response = pass_turn(chat_id, user_id, token)
        if not ok:
            bot.send_message(message.chat.id, f"⚠️ {safe_html(response)}")
        return

    match = INVALID_RE.match(text)
    if match:
        bot.send_message(
            message.chat.id,
            "⚠️ Bu daş hazırkı masaya uyğun deyil.",
        )


# ============================================================
# 13. ERROR HANDLING AND STARTUP
# ============================================================

def run_polling():
    while True:
        try:
            print("DominOzan polling started.", flush=True)
            bot.infinity_polling(
                timeout=30,
                long_polling_timeout=30,
                skip_pending=True,
                allowed_updates=["message", "callback_query", "inline_query"],
            )
        except Exception as exc:
            print(f"Polling error: {exc}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    connect_database()

    health_thread = threading.Thread(
        target=run_web_server,
        daemon=True,
        name="health-server",
    )
    health_thread.start()

    print(f"DominOzan @{BOT_USERNAME} is ready.", flush=True)
    run_polling()
