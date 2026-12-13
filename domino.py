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
from PIL import Image, ImageDraw, ImageFont

# ==========================================
# 2. AYARLAR VƏ ENVIRONMENT VARIABLES
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MONGO_URI = os.getenv("MONGO_URI", "")
PORT = int(os.getenv("PORT", 8080))

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN tapılmadı! Render Environment Variables bölməsinə əlavə edin.")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
BOT_USERNAME = bot.get_me().username  # Avtomatik DominOzan götürəcək

# Çoxaxınlılıq (Thread Safety) üçün kilid
game_lock = threading.RLock()

# Aktiv oyunların RAM-da saxlanması: {chat_id: game_dict}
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
        pass  # Konsolu lazımsız HTTP logları ilə doldurmamaq üçün

def run_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    print(f"Web server {PORT} portunda işə düşdü...")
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
        print("MongoDB Atlas bağlantısı uğurludur!")
    except Exception as e:
        print(f"MongoDB bağlantı xətası: {e}")

def update_stats(user_id, full_name, chat_id, chat_title, won=False, points=0):
    """Oyunun əsas axınını bloklamadan bazanı yeniləyir."""
    if users_col is None or groups_col is None:
        return
    try:
        # İstifadəçi strukturunu yoxla və yenilə
        users_col.update_one(
            {"user_id": user_id},
            {
                "$set": {"full_name": full_name},
                "$inc": {
                    "score": points,
                    "wins": 1 if won else 0,
                    "games": 1
                }
            },
            upsert=True
        )
        # Qrup strukturunu yoxla və yenilə
        if chat_id < 0:
            groups_col.update_one(
                {"chat_id": chat_id},
                {
                    "$set": {"title": chat_title or "Qrup"},
                    "$inc": {"games_played": 1}
                },
                upsert=True
            )
    except Exception as e:
        print(f"DB yazma xətası (oyuna təsir etmədi): {e}")

# ==========================================
# 5. KÖMƏKÇİ FUNKSİYALAR (MƏTN VƏ QRAFİKA)
# ==========================================
def normalize_text(text: str) -> str:
    """Azərbaycan hərflərini (ə, ı, ö, ü, ğ, ş, ç, İ/i) düzgün normallaşdırır."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = text.replace("İ", "i").replace("I", "ı")
    text = text.casefold().replace("i\u0307", "i")
    return text.strip()

def get_sender_info(message):
    """Adi istifadəçiləri və Anonim Adminləri (GroupAnonymousBot) tanıyır."""
    if message.sender_chat and message.from_user.username == "GroupAnonymousBot":
        return message.sender_chat.id, message.sender_chat.title or "Anonim Admin"
    return message.from_user.id, message.from_user.first_name

def create_deck():
    """28 ədəd klassik domino daşı yaradır və qarışdırır."""
    deck = [(i, j) for i in range(7) for j in range(i, 7)]
    random.shuffle(deck)
    return deck

def draw_board_image(game):
    """Şəkildəki kimi vizual domino stolu şəkli generasiya edir."""
    width, height = 800, 380
    img = Image.new("RGB", (width, height), color=(58, 38, 24))  # Tünd qəhvəyi taxta fon
    draw = ImageDraw.Draw(img)

    # Çərçivə və daxili stol sahəsi
    draw.rounded_rectangle([15, 15, width - 15, height - 15], radius=25, fill=(78, 50, 31), outline=(140, 95, 55), width=4)
    draw.rounded_rectangle([35, 130, width - 35, height - 25], radius=15, fill=(105, 68, 42), outline=(160, 115, 70), width=2)

    # Oyunçuların avatar dairələri və daş sayları
    players = game["players"]
    count = len(players)
    step = width // (count + 1)

    for idx, p in enumerate(players):
        cx = step * (idx + 1)
        cy = 55
        is_turn = (idx == game["turn_idx"])
        ring_color = (241, 196, 15) if is_turn else (180, 180, 180)
        fill_color = (41, 128, 185) if idx % 2 == 0 else (230, 126, 34)

        draw.ellipse([cx - 26, cy - 26, cx + 26, cy + 26], fill=fill_color, outline=ring_color, width=4)
        initial = p["name"][0].upper() if p["name"] else "?"
        draw.text((cx - 7, cy - 10), initial, fill=(255, 255, 255))

        # Daş sayı nişanı
        draw.ellipse([cx + 10, cy + 8, cx + 30, cy + 28], fill=(30, 30, 30), outline=(255, 255, 255), width=1)
        draw.text((cx + 16, cy + 11), str(len(p["hand"])), fill=(255, 255, 255))

        # Oyunçu adı
        short_name = p["name"][:10]
        draw.text((cx - 25, cy + 32), short_name, fill=(255, 240, 210))

    # Növbə və Bazar məlumatı
    current_player = players[game["turn_idx"]]["name"]
    draw.rounded_rectangle([240, 112, 460, 142], radius=12, fill=(212, 172, 13))
    draw.text((260, 120), f"{current_player[:12]} novbesidir", fill=(30, 20, 10))

    draw.rounded_rectangle([580, 112, 740, 142], radius=12, fill=(35, 25, 18))
    draw.text((600, 120), f"Bazar: {len(game['bazaar'])} das", fill=(255, 255, 255))

    # Stoldakı daşların çəkilməsi
    board = game["board"]
    if not board:
        draw.text((310, 240), "Stol bosdur - ilk dasi at!", fill=(245, 230, 200))
    else:
        # Son 10 daşı göstər ki, ekrana sığsın
        visible_board = board[-10:]
        start_x = 55
        y = 225
        for left_val, right_val in visible_board:
            draw.rounded_rectangle([start_x, y, start_x + 64, y + 36], radius=6, fill=(245, 245, 240), outline=(30, 30, 30), width=2)
            draw.line([start_x + 32, y + 3, start_x + 32, y + 33], fill=(40, 40, 40), width=2)
            draw.text((start_x + 12, y + 11), str(left_val), fill=(10, 10, 10))
            draw.text((start_x + 44, y + 11), str(right_val), fill=(10, 10, 10))
            start_x += 68

    bio = io.BytesIO()
    bio.name = "board.png"
    img.save(bio, "PNG")
    bio.seek(0)
    return bio

def get_valid_moves(hand, board):
    """Oyunçunun əlində stola uyğun gələn daşların indeksini qaytarır."""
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
# 6. KOMANDALAR (/oyna, /dayan, /men, /xal, /qlobal, /qruplar)
# ==========================================
@bot.message_handler(commands=["start", "help"])
def cmd_start(message):
    text = (
        "🎲 <b>DominOzan</b> oyun botuna xoş gəlmisiniz!\n\n"
        "<b>Komandalar:</b>\n"
        "• /oyna — Qrupda yeni domino oyunu başlat\n"
        "• /dayan — Aktiv oyunu dayandır\n"
        "• /men — Şəxsi statistikanı gör\n"
        "• /xal — Qrup üzrə liderlər cədvəli\n"
        "• /qlobal — Bütün oyunçular üzrə Top 10\n"
        "• /qruplar — Ən aktiv qruplar"
    )
    bot.reply_to(message, text)

@bot.message_handler(commands=["oyna"])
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
        types.InlineKeyboardButton("✅ Oyuna qoşul", callback_data="join_game"),
        types.InlineKeyboardButton("🚀 Oyunu başlat", callback_data="start_game")
    )

    bot.send_message(
        chat_id,
        f"🎲 <b>Domino Oyunu yaradıldı!</b>\n"
        f"👤 Qurucu: <b>{full_name}</b> (1/4 nəfər)\n\n"
        f"<i>Qoşulmaq üçün aşağıdakı düyməyə basın:</i>",
        reply_markup=markup
    )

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
        doc = users_col.find_one({"user_id": user_id}) or {}
        score = doc.get("score", 0)
        wins = doc.get("wins", 0)
        games = doc.get("games", 0)
        bot.reply_to(
            message,
            f"👤 <b>{full_name}</b> — Şəxsi Statistika\n\n"
            f"🏆 Qələbə: <b>{wins}</b>\n"
            f"🎮 Ümumi oyun: <b>{games}</b>\n"
            f"⭐️ Toplam xal: <b>{score}</b>"
        )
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
        lines = ["🏆 <b>DominOzan Liderlər Cədvəli (Top 10):</b>\n"]
        for i, u in enumerate(top_users, 1):
            lines.append(f"{i}. <b>{u.get('full_name', 'Oyunçu')}</b> — {u.get('score', 0)} xal ({u.get('wins', 0)} qələbə)")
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
        lines = ["🔥 <b>Ən Aktiv Qruplar:</b>\n"]
        for i, g in enumerate(top_groups, 1):
            lines.append(f"{i}. <b>{g.get('title', 'Qrup')}</b> — {g.get('games_played', 0)} oyun")
        bot.reply_to(message, "\n".join(lines))
    except Exception:
        bot.reply_to(message, "⚠️ Qruplar siyahısı yüklənmədi.")

# ==========================================
# 7. OYUN AXINI VƏ CALLBACK DÜYMƏLƏRİ
# ==========================================
def send_turn_prompt(chat_id):
    """Stol şəklini və şəkildəki 'Seçiminizi Edin 🕹' düyməsini göndərir."""
    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "playing":
            return
        current_player = game["players"][game["turn_idx"]]
        board_img = draw_board_image(game)

    bot.send_photo(chat_id, board_img)

    markup = types.InlineKeyboardMarkup(row_width=1)
    # switch_inline_query_current_chat şəkildəki kimi klaviatura üstündə daşları açır!
    markup.add(
        types.InlineKeyboardButton(
            text="Seçiminizi Edin 🕹",
            switch_inline_query_current_chat=""
        )
    )

    bot.send_message(
        chat_id,
        f"<i>{current_player['name']}</i> adlı oyunçunun növbəsidir",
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
                bot.answer_callback_query(call.id, "Siz artıq oyundasınız!")
                return
            if len(game["players"]) >= 4:
                bot.answer_callback_query(call.id, "Otaq doludur (maksimum 4 nəfər)!", show_alert=True)
                return

            game["players"].append({"id": user_id, "name": full_name, "hand": []})
            count = len(game["players"])
            bot.answer_callback_query(call.id, "Oyuna qoşuldunuz!")
            bot.send_message(
                chat_id,
                f"<b>Domino Oyunu</b> 🀄️\n✅ <i>{full_name}</i> oyuna qoşuldu! ({count}/4 nəfər)"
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
            bot.send_message(chat_id, f"🀄️ Bazarda <b>{bazaar_count}</b> daş var")

    if call.data == "start_game":
        send_turn_prompt(chat_id)

# ==========================================
# 8. INLINE MODE (ŞƏKİLDƏKİ DAŞ SEÇİM PANELİ)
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
                    description="Qrupda /oyna yazıb oyuna qoşulun.",
                    input_message_content=types.InputTextMessageContent("🎲 Domino oynamaq üçün /oyna yazın!")
                )
            )
            bot.answer_inline_query(inline_query.id, results, cache_time=0)
            return

        valid_indices = get_valid_moves(player_obj["hand"], user_game["board"]) if is_my_turn else []

        # Oyunçunun əlindəki daşları göstər
        for i, (a, b) in enumerate(player_obj["hand"]):
            can_play = (i in valid_indices)
            status_icon = "🟢" if can_play else "🔴"
            title_text = f"{status_icon} [{a} | {b}]"
            desc_text = "Stola atmaq üçün toxunun" if can_play else ("Sizin növbəniz deyil" if not is_my_turn else "Bu daş stola uyğun gəlmir")

            # Əgər oynana bilən daşdırsa, seçiləndə qrupa xüsusi kod göndərir
            msg_text = f"🀄️ Daş atıldı: <b>[{a}|{b}]</b>\n#move_{user_chat_id}_{i}" if can_play else f"👀 <i>{player_obj['name']}</i> əlindəki daşlara baxır..."

            results.append(
                types.InlineQueryResultArticle(
                    id=f"tile_{user_chat_id}_{i}_{a}_{b}",
                    title=title_text,
                    description=desc_text,
                    input_message_content=types.InputTextMessageContent(msg_text, parse_mode="HTML")
                )
            )

        # Əgər növbə oyunçudadırsa və uyğun daşı yoxdursa, Bazardan götür / Pas keç düyməsi
        if is_my_turn and not valid_indices:
            if user_game["bazaar"]:
                results.insert(0, types.InlineQueryResultArticle(
                    id=f"draw_{user_chat_id}",
                    title="📥 Bazardan daş götür",
                    description=f"Bazarda {len(user_game['bazaar'])} daş qalıb",
                    input_message_content=types.InputTextMessageContent(
                        f"📥 <b>{player_obj['name']}</b> bazardan daş götürür...\n#draw_{user_chat_id}",
                        parse_mode="HTML"
                    )
                ))
            else:
                results.insert(0, types.InlineQueryResultArticle(
                    id=f"pass_{user_chat_id}",
                    title="⏭ Pas keç (Bazar boşdur)",
                    description="Növbəni digər oyunçuya ötür",
                    input_message_content=types.InputTextMessageContent(
                        f"⏭ <b>{player_obj['name']}</b> pas keçdi!\n#pass_{user_chat_id}",
                        parse_mode="HTML"
                    )
                ))

    bot.answer_inline_query(inline_query.id, results, cache_time=0, is_personal=True)

# ==========================================
# 9. QRUPDA ATILAN DAŞLARIN EMALI
# ==========================================
@bot.message_handler(func=lambda m: m.text and ("#move_" in m.text or "#draw_" in m.text or "#pass_" in m.text))
def process_game_move(message):
    chat_id = message.chat.id
    user_id, full_name = get_sender_info(message)
    text = message.text

    with game_lock:
        game = active_games.get(chat_id)
        if not game or game["status"] != "playing":
            return

        current_player = game["players"][game["turn_idx"]]
        if current_player["id"] != user_id:
            return

        # 1. Bazardan daş götürmə
        if f"#draw_{chat_id}" in text:
            if game["bazaar"]:
                new_tile = game["bazaar"].pop()
                current_player["hand"].append(new_tile)
                bot.send_message(chat_id, f"📥 <b>{full_name}</b> bazardan 1 daş götürdü. (Bazar: {len(game['bazaar'])})")
            send_turn_prompt(chat_id)
            return

        # 2. Pas keçmə
        if f"#pass_{chat_id}" in text:
            game["pass_count"] += 1
            if game["pass_count"] >= len(game["players"]):
                # Oyun bağlandı (balıq) — ən az xalı olan qazanır
                winner = min(game["players"], key=lambda p: sum(a + b for a, b in p["hand"]))
                del active_games[chat_id]
                bot.send_message(
