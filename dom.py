# ==========================================
# 1. KİTABXANALAR VƏ İMPORTLAR
# ==========================================
import os
import io
import time
import random
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telebot
from telebot import types
from pymongo import MongoClient
from PIL import Image, ImageDraw

# ==========================================
# 2. AYARLAR VƏ ENVIRONMENT VARIABLES
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MONGO_URI = os.getenv("MONGO_URI", "")
PORT = int(os.getenv("PORT", 8080))

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN tapılmadı!")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
BOT_USERNAME = bot.get_me().username

game_lock = threading.RLock()
active_games = {}

# ==========================================
# 3. RENDER WEB SERVICE (HEALTH CHECK SERVER)
# ==========================================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"DominOzan Bot is running!")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, format, *args):
        pass

def run_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    print(f"Web server {PORT} portunda işə düşdü...", flush=True)
    server.serve_forever()

# ==========================================
# 4. MONGODB ATLAS VERİLƏNLƏR BAZASI
# ==========================================
users_col = None
groups_col = None

if MONGO_URI:
    try:
        mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        db = mongo_client["dominozan_db"]
        users_col = db["users"]
        groups_col = db["groups"]
        print("MongoDB Atlas bağlantısı uğurludur!", flush=True)
    except Exception as e:
        print(f"MongoDB bağlantı xətası: {e}", flush=True)

def update_stats(user_id, full_name, chat_id, chat_title, won=False, points=0):
    if users_col is None or groups_col is None:
        return
    try:
        users_col.update_one(
            {"user_id": int(user_id)},
            {
                "$set": {"full_name": str(full_name)},
                "$inc": {
                    "score": int(points),
                    "wins": 1 if won else 0,
                    "games": 1
                }
            },
            upsert=True
        )
    except Exception as e:
        print(f"Users DB xətası: {e}", flush=True)

    if int(chat_id) < 0:
        try:
            groups_col.update_one(
                {"chat_id": int(chat_id)},
                {
                    "$set": {"title": str(chat_title or "Qrup")},
                    "$inc": {"games_played": 1}
                },
                upsert=True
            )
        except Exception as e:
            print(f"Groups DB xətası: {e}", flush=True)

# ==========================================
# 5. KÖMƏKÇİ FUNKSİYALAR (MƏTN VƏ QRAFİKA)
# ==========================================
def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = text.replace("İ", "i").replace("I", "ı")
    text = text.casefold().replace("i\u0307", "i")
    return text.strip()

def get_sender_info(message):
    if (
        message.sender_chat
        and message.from_user
        and message.from_user.username == "GroupAnonymousBot"
    ):
        return message.sender_chat.id, message.sender_chat.title or "Anonim Admin"
    return message.from_user.id, message.from_user.first_name

def create_deck():
    deck = [(i, j) for i in range(7) for j in range(i, 7)]
    random.shuffle(deck)
    return deck

def draw_pips(draw, x0, y0, size, value, color=(20, 20, 20)):
    if value == 0:
        return
    r = max(2, size // 11)
    c = size // 2
    q1 = size // 4
    q3 = (size * 3) // 4

    pip_coords = {
        1: [(c, c)],
        2: [(q1, q1), (q3, q3)],
        3: [(q1, q1), (c, c), (q3, q3)],
        4: [(q1, q1), (q3, q1), (q1, q3), (q3, q3)],
        5: [(q1, q1), (q3, q1), (c, c), (q1, q3), (q3, q3)],
        6: [(q1, q1), (q3, q1), (q1, c), (q3, c), (q1, q3), (q3, q3)],
    }

    for px, py in pip_coords.get(value, []):
        draw.ellipse([x0 + px - r, y0 + py - r, x0 + px + r, y0 + py + r], fill=color)

def draw_board_image(game):
    width, height = 840, 410
    img = Image.new("RGB", (width, height), color=(18, 20, 24))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [12, 12, width - 12, height - 12],
        radius=26,
        fill=(26, 29, 35),
        outline=(212, 175, 55),
        width=3
    )

    draw.rounded_rectangle(
        [28, 138, width - 28, height - 24],
        radius=18,
        fill=(16, 56, 42),
        outline=(212, 175, 55),
        width=2
    )

    draw.text((34, 22), "DOMINOZAN", fill=(212, 175, 55))

    players = game["players"]
    count = len(players)
    step = width // (count + 1)

    avatar_colors = [
        (36, 113, 163),
        (192, 57, 43),
        (142, 68, 173),
        (211, 84, 0)
    ]

    for idx, p in enumerate(players):
        cx = step * (idx + 1)
        cy = 58
        is_turn = (idx == game["turn_idx"])
        ring_color = (241, 196, 15) if is_turn else (90, 95, 105)
        ring_width = 4 if is_turn else 2
        fill_color = avatar_colors[idx % len(avatar_colors)]

        if is_turn:
            draw.ellipse([cx - 30, cy - 30, cx + 30, cy + 30], outline=(241, 196, 15), width=1)

        draw.ellipse([cx - 25, cy - 25, cx + 25, cy + 25], fill=fill_color, outline=ring_color, width=ring_width)
        initial = p["name"][0].upper() if p["name"] else "?"
        draw.text((cx - 4, cy - 6), initial, fill=(255, 255, 255))

        draw.ellipse([cx + 11, cy + 9, cx + 31, cy + 29], fill=(212, 175, 55), outline=(18, 20, 24), width=2)
        draw.text((cx + 18, cy + 13), str(len(p["hand"])), fill=(18, 20, 24))

        short_name = p["name"][:11]
        name_color = (241, 196, 15) if is_turn else (210, 215, 220)
        draw.text((cx - 28, cy + 33), short_name, fill=name_color)

    current_player = players[game["turn_idx"]]["name"]
    draw.rounded_rectangle([195, 120, 485, 150], radius=14, fill=(212, 175, 55), outline=(18, 20, 24), width=2)
    draw.text((225, 129), f"Novbe: {current_player[:15]}", fill=(18, 20, 24))

    draw.rounded_rectangle([545, 120, 745, 150], radius=14, fill=(26, 29, 35), outline=(212, 175, 55), width=2)
    draw.text((575, 129), f"Bazar: {len(game['bazaar'])} das", fill=(241, 196, 15))

    board = game["board"]
    if not board:
        draw.text((315, 255), "Stol bosdur - ilk dasi atin!", fill=(220, 235, 225))
    else:
        visible_board = board[-10:]
        tile_w, tile_h = 68, 36
        gap = 6
        total_w = len(visible_board) * tile_w + (len(visible_board) - 1) * gap
        start_x = (width - total_w) // 2
        y = 242

        for left_val, right_val in visible_board:
            draw.rounded_rectangle([start_x + 2, y + 3, start_x + tile_w + 2, y + tile_h + 3], radius=6, fill=(10, 32, 24))
            draw.rounded_rectangle(
                [start_x, y, start_x + tile_w, y + tile_h],
                radius=6,
                fill=(250, 246, 236),
                outline=(35, 35, 35),
                width=2
            )
            mid_x = start_x + tile_w // 2
            draw.line([mid_x, y + 4, mid_x, y + tile_h - 4], fill=(60, 60, 60), width=2)

            draw_pips(draw, start_x + 1, y + 1, 34, left_val, color=(20, 20, 20))
            right_color = (180, 35, 35) if right_val == 6 else (20, 20, 20)
            draw_pips(draw, mid_x + 1, y + 1, 34, right_val, color=right_color)

            start_x += tile_w + gap

    bio = io.BytesIO()
    bio.name = "board.png"
    img.save(bio, "PNG")
    bio.seek(0)
    return bio

def get_valid_moves(hand, board):
    if not board:
        return list(range(len(hand)))
    left_end = board[0][0]
    right_end = board[-1][1]
    valid = []
    for idx, (a, b) in enumerate(hand):
        if a in (left_end, right_end) or b in (left_end, right_end):
            valid.append(idx)
    return valid

# ==========================================
# 6. KOMANDALAR (/domino, /dayan, /men, /xal, /qlobal, /qruplar)
# ==========================================
@bot.message_handler(commands=["start", "help"])
def cmd_start(message):
    text = (
        "🀄️ <b>DOMİNOZAN</b> — Klassik Domino Klubu\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• /domino — Qrupda yeni oyun başlat\n"
        "• /dayan — Aktiv oyunu dayandır\n"
        "• /men — Şəxsi statistikanı gör\n"
        "• /xal — Qrup üzrə liderlər cədvəli\n"
        "• /qlobal — Bütün oyunçular üzrə Top 10\n"
        "• /qruplar — Ən aktiv qruplar"
    )
    bot.reply_to(message, text)

@bot.message_handler(commands=["domino"])
def cmd_play(message):
    if message.chat.type == "private":
        bot.reply_to(message, "⚠️ Domino oyunu yalnız <b>qruplarda</b> oynanıla bilər!")
        return

    chat_id = message.chat.id
    user_id, full_name = get_sender_info(message)

    with game_lock:
        if chat_id in active_games:
            bot.reply_to(message, "⚠️ Bu qrupda artıq aktiv oyun var! Bitirmək üçün /dayan yazın.")
            return

        active_games[chat_id] = {
            "status": "lobby",
            "creator_id": user_id,
            "chat_title": message.chat.title,
            "players": [{"id": user_id, "name": full_name, "hand": []}],
            "bazaar": [],
            "board": [],
            "turn_idx": 0,
            "pass_count": 0
        }

    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton("🀄️ Oyuna qoşul", callback_data="join_game"),
        types.InlineKeyboardButton("👑 Oyunu başlat", callback_data="start_game")
    )

    msg = (
        f"🀄️ <b>DOMİNOZAN MASASI AÇILDI</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👑 Masa sahibi: <b>{full_name}</b>\n"
        f"👥 Oyunçular: <b>1 / 4 nəfər</b>\n\n"
        f"<i>Qoşulmaq üçün aşağıdakı düyməyə toxunun:</i>"
    )
    bot.send_message(chat_id, msg, reply_markup=markup)

@bot.message_handler(commands=["dayan"])
def cmd_stop(message):
    chat_id = message.chat.id
    with game_lock:
        if chat_id in active_games:
            del active_games[chat_id]
            bot.reply_to(message, "🛑 Aktiv domino oyunu dayandırıldı.")
        else:
            bot.reply_to(message, "ℹ️ Hazırda bu qrupda aktiv oyun yoxdur.")

@bot.message_handler(commands=["men"])
def cmd_me(message):
    user_id, full_name = get_sender_info(message)
    if users_col is None:
        bot.reply_to(message, "⚠️ Verilənlər bazası qoşulmayıb.")
        return
    try:
        doc = users_col.find_one({"user_id": int(user_id)}) or {}
        score = doc.get("score", 0)
        wins = doc.get("wins", 0)
        games = doc.get("games", 0)
        msg = (
            f"👤 <b>{full_name}</b> — Oyunçu Kartı\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🏆 Qələbə: <b>{wins}</b>\n"
            f"🎲 Ümumi oyun: <b>{games}</b>\n"
            f"👑 Toplam xal: <b>{score}</b>"
        )
        bot.reply_to(message, msg)
    except Exception:
        bot.reply_to(message, "⚠️ Statistika oxunarkən xəta baş verdi.")

@bot.message_handler(commands=["xal", "qlobal"])
def cmd_leaderboard(message):
    if users_col is None:
        bot.reply_to(message, "⚠️ Verilənlər bazası qoşulmayıb.")
        return
    try:
        top_users = list(users_col.find().sort("score", -1).limit(10))
        if not top_users:
            bot.reply_to(message, "📊 Hələ heç kim xal toplamayıb.")
            return
        lines = [
            "🏆 <b>DOMİNOZAN LİDERLƏR CƏDVƏLİ</b>",
            "━━━━━━━━━━━━━━━━━━━━"
        ]
        medals = ["🥇", "🥈", "🥉"]
        for i, u in enumerate(top_users, 1):
            prefix = medals[i - 1] if i <= 3 else f"<b>{i}.</b>"
            name = u.get("full_name", "Oyunçu")
            sc = u.get("score", 0)
            wn = u.get("wins", 0)
            lines.append(f"{prefix} <b>{name}</b> — {sc} xal ({wn} qələbə)")
        bot.reply_to(message, "\n".join(lines))
    except Exception:
        bot.reply_to(message, "⚠️ Cədvəl yüklənmədi.")

@bot.message_handler(commands=["qruplar"])
def cmd_groups(message):
    if groups_col is None:
        bot.reply_to(message, "⚠️ Verilənlər bazası qoşulmayıb.")
        return
    try:
        top_groups = list(groups_col.find().sort("games_played", -1).limit(10))
        if not top_groups:
            bot.reply_to(message, "📊 Hələ qeydə alınmış qrup yoxdur.")
            return
        lines = [
            "🔥 <b>ƏN AKTİV QRUPLAR</b>",
            "━━━━━━━━━━━━━━━━━━━━"
        ]
        for i, g in enumerate(top_groups, 1):
            title = g.get("title", "Qrup")
            gp = g.get("games_played", 0)
            lines.append(f"<b>{i}.</b> <b>{title}</b> — {gp} oyun")
        bot.reply_to(message, "\n".join(lines))
    except Exception:
        bot.reply_to(message, "⚠️ Qruplar siyahısı yüklənmədi.")

# ==========================================
# 7. OYUN AXINI VƏ CALLBACK DÜYMƏLƏRİ
# ==========================================
def send_turn_prompt(chat_id):
    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "playing":
            return
        current_player = game["players"][game["turn_idx"]]
        board_img = draw_board_image(game)

    bot.send_photo(chat_id, board_img)

    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton(
            text="🀄️ Daş Seçin",
            switch_inline_query_current_chat=""
        )
    )

    bot.send_message(
        chat_id,
        f"⏳ Növbə: <b>{current_player['name']}</b>",
        reply_markup=markup
    )

@bot.callback_query_handler(func=lambda call: call.data in ["join_game", "start_game"])
def handle_lobby_callbacks(call):
    chat_id = call.message.chat.id
    user_id = call.from_user.id
    full_name = call.from_user.first_name

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "lobby":
            bot.answer_callback_query(call.id, "Bu oyun artıq aktiv deyil!", show_alert=True)
            return

        if call.data == "join_game":
            if any(p["id"] == user_id for p in game["players"]):
                bot.answer_callback_query(call.id, "Siz artıq masadasınız!")
                return
            if len(game["players"]) >= 4:
                bot.answer_callback_query(call.id, "Masa doludur (maksimum 4 nəfər)!", show_alert=True)
                return

            game["players"].append({"id": user_id, "name": full_name, "hand": []})
            count = len(game["players"])
            bot.answer_callback_query(call.id, "Masaya qoşuldunuz!")
            bot.send_message(
                chat_id,
                f"🀄️ <b>{full_name}</b> masaya qoşuldu! (<b>{count}/4</b> nəfər)"
            )

        elif call.data == "start_game":
            if len(game["players"]) < 2:
                bot.answer_callback_query(call.id, "Başlamaq üçün ən azı 2 oyunçu lazımdır!", show_alert=True)
                return

            deck = create_deck()
            for p in game["players"]:
                p["hand"] = [deck.pop() for _ in range(7)]

            game["bazaar"] = deck
            game["status"] = "playing"
            game["turn_idx"] = 0
            bazaar_count = len(game["bazaar"])

            bot.answer_callback_query(call.id, "Oyun başladı!")
            bot.send_message(
                chat_id,
                f"👑 Oyun başladı! Bazarda <b>{bazaar_count}</b> daş var."
            )

    if call.data == "start_game":
        send_turn_prompt(chat_id)

# ==========================================
# 8. INLINE MODE (DAŞ SEÇİM PANELİ)
# ==========================================
@bot.inline_handler(func=lambda query: True)
def handle_inline_tiles(inline_query):
    user_id = inline_query.from_user.id
    results = []

    with game_lock:
        user_game = None
        user_chat_id = None
        player_obj = None
        is_my_turn = False

        for cid, g in active_games.items():
            if g["status"] == "playing":
                for idx, p in enumerate(g["players"]):
                    if p["id"] == user_id:
                        user_game = g
                        user_chat_id = cid
                        player_obj = p
                        is_my_turn = (idx == g["turn_idx"])
                        break
            if user_game:
                break

        if not user_game or not player_obj:
            results.append(
                types.InlineQueryResultArticle(
                    id="no_game",
                    title="Aktiv oyununuz tapılmadı",
                    description="Qrupda /domino yazıb oyuna qoşulun.",
                    input_message_content=types.InputTextMessageContent(
                        "🀄️ Domino oynamaq üçün /domino yazın!"
                    )
                )
            )
            bot.answer_inline_query(inline_query.id, results, cache_time=0)
            return

        valid_indices = get_valid_moves(player_obj["hand"], user_game["board"]) if is_my_turn else []

        for i, (a, b) in enumerate(player_obj["hand"]):
            can_play = (i in valid_indices)
            status_icon = "🟢" if can_play else "🔴"
            title_text = f"{status_icon} [{a} | {b}]"
            if can_play:
                desc_text = "Stola atmaq üçün toxunun"
                msg_text = f"🀄️ Daş atıldı: <b>[{a}|{b}]</b>\n#move_{user_chat_id}_{i}"
            else:
                desc_text = "Sizin növbəniz deyil" if not is_my_turn else "Bu daş stola uyğun gəlmir"
                msg_text = f"👀 <i>{player_obj['name']}</i> daşlarına baxır..."

            results.append(
                types.InlineQueryResultArticle(
                    id=f"tile_{user_chat_id}_{i}_{a}_{b}",
                    title=title_text,
                    description=desc_text,
                    input_message_content=types.InputTextMessageContent(msg_text, parse_mode="HTML")
                )
            )

        if is_my_turn and not valid_indices:
            if user_game["bazaar"]:
                draw_msg = f"📥 <b>{player_obj['name']}</b> bazardan daş götürür...\n#draw_{user_chat_id}"
                results.insert(0, types.InlineQueryResultArticle(
                    id=f"draw_{user_chat_id}",
                    title="📥 Bazardan daş götür",
                    description=f"Bazarda {len(user_game['bazaar'])} daş qalıb",
                    input_message_content=types.InputTextMessageContent(draw_msg, parse_mode="HTML")
                ))
            else:
                pass_msg = f"⏭ <b>{player_obj['name']}</b> pas keçdi!\n#pass_{user_chat_id}"
                results.insert(0, types.InlineQueryResultArticle(
                    id=f"pass_{user_chat_id}",
                    title="⏭ Pas keç (Bazar boşdur)",
                    description="Növbəni digər oyunçuya ötür",
                    input_message_content=types.InputTextMessageContent(pass_msg, parse_mode="HTML")
                ))

    bot.answer_inline_query(inline_query.id, results, cache_time=0, is_personal=True)

# ==========================================
# 9. QRUPDA ATILAN DAŞLARIN EMALI
# ==========================================
@bot.message_handler(func=lambda m: m.text and ("#move_" in m.text or "#draw_" in m.text or "#pass_" in m.text))
@bot.message_handler(func=lambda m: m.text and ("#move_" in m.text or "#draw_" in m.text or "#pass_" in m.text))
def process_game_move(message):
    chat_id = message.chat.id
    user_id, full_name = get_sender_info(message)
    text = message.text
    next_turn = False

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "playing":
            return

        current_player = game["players"][game["turn_idx"]]
        if current_player["id"] != user_id:
            return

        if f"#draw_{chat_id}" in text:
            if game["bazaar"]:
                new_tile = game["bazaar"].pop()
                current_player["hand"].append(new_tile)
                rem = len(game["bazaar"])
                bot.send_message(
                    chat_id,
                    f"📥 <b>{full_name}</b> bazardan 1 daş götürdü. (Bazar: {rem})"
                )
            next_turn = True

        elif f"#pass_{chat_id}" in text:
            game["pass_count"] += 1
            if game["pass_count"] >= len(game["players"]):
                winner = min(game["players"], key=lambda p: sum(a + b for a, b in p["hand"]))
                del active_games[chat_id]
                update_stats(winner["id"], winner["name"], chat_id, message.chat.title, won=True, points=15)
                win_msg = (
                    f"🐟 <b>OYUN BAĞLANDI (BALIQ)!</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🏆 Ən az xalla qalib: <b>{winner['name']}</b> (+15 xal)"
                )
                bot.send_message(chat_id, win_msg)
                return

            game["turn_idx"] = (game["turn_idx"] + 1) % len(game["players"])
            next_turn = True

        elif f"#move_{chat_id}_" in text:
            try:
                part = text.split(f"#move_{chat_id}_")[1].strip().split()[0]
                tile_idx = int(part)
            except (IndexError, ValueError):
                return

            if tile_idx < 0 or tile_idx >= len(current_player["hand"]):
                return

            tile = current_player["hand"][tile_idx]
            board = game["board"]

            placed = False
            if not board:
                board.append(tile)
                placed = True
            else:
                left_end = board[0][0]
                right_end = board[-1][1]
                a, b = tile

                if b == left_end:
                    board.insert(0, (a, b))
                    placed = True
                elif a == left_end:
                    board.insert(0, (b, a))
                    placed = True
                elif a == right_end:
                    board.append((a, b))
                    placed = True
                elif b == right_end:
                    board.append((b, a))
                    placed = True

            if not placed:
                bot.send_message(chat_id, "⚠️ Bu daş stoldakı uclara uyğun gəlmir!")
                return

            current_player["hand"].pop(tile_idx)
            game["pass_count"] = 0

            if len(current_player["hand"]) == 0:
                bonus = sum(x + y for p in game["players"] for x, y in p["hand"])
                total_pts = max(10, bonus)
                del active_games[chat_id]
                update_stats(user_id, full_name, chat_id, message.chat.title, won=True, points=total_pts)
                end_msg = (
                    f"👑 <b>DOMİNO! OYUN BİTDİ!</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🏆 Qalib: <b>{full_name}</b> (+{total_pts} xal)"
                )
                bot.send_message(chat_id, end_msg)
                return

            game["turn_idx"] = (game["turn_idx"] + 1) % len(game["players"])
            next_turn = True

    if next_turn:
        send_turn_prompt(chat_id)

# ==========================================
# 10. İŞƏ SALMA (POLLING + 409 QORUMASI)
# ==========================================
if __name__ == "__main__":
    threading.Thread(target=run_web_server, daemon=True).start()

    try:
        bot.remove_webhook()
    except Exception:
        pass

    print(f"@{BOT_USERNAME} (DominOzan) polling rejimində işə düşdü...", flush=True)

    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=25, skip_pending=True)
        except Exception as e:
            print(f"Polling xətası (5 saniyə sonra yenidən qoşulur): {e}", flush=True)
            time.sleep(5)
