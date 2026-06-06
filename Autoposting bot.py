import sys
import sqlite3
import json
import logging
import time
from datetime import datetime, timedelta
from typing import List, Dict, Optional
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from apscheduler.schedulers.background import BackgroundScheduler

#настройки бота
BOT_TOKEN = "8049407466:AAGhNiQ6N792jbfCxcEJu7-0Uq01EztowZI"
CHANNEL_ID = "@WOMAXTRED"  # Ваш канал
ADMIN_CHAT_ID = None  # Будет автоматически получен при первом запуске
DATABASE = "scheduled_posts.db"

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

bot = telebot.TeleBot(BOT_TOKEN)
scheduler = BackgroundScheduler()
user_temp_data = {}

# временное хранилище для альбомов медиа
pending_albums = {}

# база данных для хранения времени публикации постов
def init_db():
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS scheduled_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            publish_time TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            text TEXT,
            media_list TEXT,
            reply_markup TEXT,
            status TEXT DEFAULT 'scheduled'
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS admins (
            chat_id INTEGER PRIMARY KEY,
            username TEXT,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

def add_scheduled_post(publish_time: datetime, channel_id: str, text: str = None,
                       media_list: List[Dict] = None, reply_markup: dict = None) -> int:
    """Сохраняет запланированный пост"""
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    media_json = json.dumps(media_list) if media_list else None
    markup_json = json.dumps(reply_markup) if reply_markup else None
    c.execute('''
        INSERT INTO scheduled_posts (publish_time, channel_id, text, media_list, reply_markup, status)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (publish_time.isoformat(), channel_id, text, media_json, markup_json, 'scheduled'))
    post_id = c.lastrowid
    conn.commit()
    conn.close()
    return post_id

def get_due_posts() -> List[Dict]:
    """Получает все посты, время которых наступило"""
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    now = datetime.now().isoformat()
    c.execute('''
        SELECT id, publish_time, channel_id, text, media_list, reply_markup
        FROM scheduled_posts
        WHERE status = 'scheduled' AND publish_time <= ?
    ''', (now,))
    rows = c.fetchall()
    conn.close()
    
    posts = []
    for row in rows:
        posts.append({
            'id': row[0],
            'publish_time': row[1],
            'channel_id': row[2],
            'text': row[3],
            'media_list': json.loads(row[4]) if row[4] else None,
            'reply_markup': json.loads(row[5]) if row[5] else None
        })
    return posts

def update_post_status(post_id: int, status: str):
    """Обновляет статус поста"""
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute("UPDATE scheduled_posts SET status = ? WHERE id = ?", (status, post_id))
    conn.commit()
    conn.close()

def delete_post_by_id(post_id: int) -> bool:
    """Полностью удаляет пост из БД"""
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute("DELETE FROM scheduled_posts WHERE id = ? AND status IN ('scheduled', 'cancelled')", (post_id,))
    affected = c.rowcount
    conn.commit()
    conn.close()
    return affected > 0

def get_all_scheduled_posts() -> List[Dict]:
    """Получает все запланированные посты"""
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute('''
        SELECT id, publish_time, text, status
        FROM scheduled_posts
        WHERE status = 'scheduled'
        ORDER BY publish_time ASC
    ''')
    rows = c.fetchall()
    conn.close()
    return [{'id': r[0], 'publish_time': r[1], 'text': (r[2][:50] if r[2] else '(без текста)'), 'status': r[3]} for r in rows]

def cancel_post(post_id: int) -> bool:
    """Отменяет запланированный пост """
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute("UPDATE scheduled_posts SET status = 'cancelled' WHERE id = ? AND status = 'scheduled'", (post_id,))
    affected = c.rowcount
    conn.commit()
    conn.close()
    return affected > 0

# отправка ошибок администратору в телеграмм
def send_error_to_admin(error_message: str, is_critical: bool = True):
    try:
        global ADMIN_CHAT_ID
        if not ADMIN_CHAT_ID:
            conn = sqlite3.connect(DATABASE)
            c = conn.cursor()
            c.execute("SELECT chat_id FROM admins LIMIT 1")
            row = c.fetchone()
            conn.close()
            if row:
                ADMIN_CHAT_ID = row[0]
        
        if ADMIN_CHAT_ID:
            if is_critical:
                bot.send_message(ADMIN_CHAT_ID, f"🚨 КРИТИЧЕСКАЯ ОШИБКА!\n\n{error_message}")
            else:
                bot.send_message(ADMIN_CHAT_ID, f"⚠️ Ошибка:\n\n{error_message}")
    except Exception as e:
        logger.error(f"Не удалось отправить ошибку администратору: {e}")
#регистрация администратора
def register_admin(chat_id: int, username: str = None):
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO admins (chat_id, username) VALUES (?, ?)", (chat_id, username))
    conn.commit()
    conn.close()
    global ADMIN_CHAT_ID
    if not ADMIN_CHAT_ID:
        ADMIN_CHAT_ID = chat_id

# проверка прав бота, является ли бот администратором
def check_bot_permissions_and_notify():
    try:
        chat = bot.get_chat(CHANNEL_ID)
        channel_title = chat.title
        bot_info = bot.get_me()
        bot_username = bot_info.username
        member = bot.get_chat_member(CHANNEL_ID, bot_info.id)
        
        if member.status == 'administrator' or member.status == 'creator':
            return True, f"✅ Бот является администратором канала '{channel_title}' и может публиковать сообщения."
        else:
            error_msg = (f"❌ Бот НЕ является администратором канала!\n\n"
                        f"📢 Канал: {channel_title} ({CHANNEL_ID})\n"
                        f"🤖 Бот: @{bot_username}\n"
                        f"📊 Текущий статус: {member.status}\n\n"
                        f"🔧 Решение:\n"
                        f"1. Перейдите в канал {CHANNEL_ID}\n"
                        f"2. Откройте 'Управление каналом' → 'Администраторы'\n"
                        f"3. Добавьте бота @{bot_username}\n"
                        f"4. Обязательно дайте право 'Публикация сообщений'")
            send_error_to_admin(error_msg, is_critical=True)
            return False, error_msg
            
    except Exception as e:
        error_msg = (f"❌ Ошибка при проверке доступа к каналу!\n\n"
                    f"📢 Канал: {CHANNEL_ID}\n"
                    f"🔍 Детали: {str(e)}\n\n"
                    f"🔧 Возможные причины:\n"
                    f"• Бот не добавлен в канал\n"
                    f"• Неправильный ID канала\n"
                    f"• Проблемы с интернет-соединением")
        send_error_to_admin(error_msg, is_critical=True)
        return False, error_msg

# публикация запланированного поста
def publish_post(post: Dict):
    try:
        channel_id = post['channel_id']
        text = post.get('text')
        media_list = post.get('media_list')
        reply_markup_dict = post.get('reply_markup')
        
        reply_markup = None
        if reply_markup_dict:
            markup = InlineKeyboardMarkup()
            for btn in reply_markup_dict.get('inline_keyboard', []):
                for btn_data in btn:
                    markup.add(InlineKeyboardButton(text=btn_data['text'], url=btn_data['url']))
            reply_markup = markup
        
        if media_list:
            if len(media_list) == 1:
                media = media_list[0]
                if media['type'] == 'photo':
                    bot.send_photo(channel_id, photo=media['file_id'], caption=text, reply_markup=reply_markup)
                elif media['type'] == 'video':
                    bot.send_video(channel_id, video=media['file_id'], caption=text, reply_markup=reply_markup)
                elif media['type'] == 'document':
                    bot.send_document(channel_id, document=media['file_id'], caption=text, reply_markup=reply_markup)
                else:
                    bot.send_message(channel_id, text=text, reply_markup=reply_markup)
            else:
                from telebot.types import InputMediaPhoto, InputMediaVideo
                media_group = []
                for m in media_list:
                    if m['type'] == 'photo':
                        media_group.append(InputMediaPhoto(m['file_id']))
                    elif m['type'] == 'video':
                        media_group.append(InputMediaVideo(m['file_id']))
                if media_group:
                    # Отправляем альбом
                    if text and len(media_group) > 0:
                        media_group[0].caption = text
                    bot.send_media_group(channel_id, media_group)
                    # Если есть кнопки, отправляем их отдельным пустым сообщением (без текста)
                    if reply_markup:
                        bot.send_message(channel_id, text="", reply_markup=reply_markup)
                else:
                    bot.send_message(channel_id, text=text, reply_markup=reply_markup)
        else:
            # Только текст
            bot.send_message(channel_id, text=text, reply_markup=reply_markup)
        
        update_post_status(post['id'], 'published')
        logger.info(f"✅ Пост {post['id']} опубликован в {channel_id}")
    except Exception as e:
        error_msg = f"Ошибка публикации поста {post['id']}: {str(e)}"
        logger.error(error_msg)
        send_error_to_admin(error_msg, is_critical=False)
#периодическая проверка готовых к публикации постов
def check_and_publish():
    posts = get_due_posts()
    for post in posts:
        publish_post(post)

# вывод доступных команд
@bot.message_handler(commands=['start'])
def cmd_start(message):
    register_admin(message.chat.id, message.from_user.username)
    success, result = check_bot_permissions_and_notify()
    
    if success:
        text = (
            "👋 Привет! Я бот для автоматической публикации в Telegram канал.\n\n"
            "✅ Статус: Бот является администратором канала и готов к работе!\n\n"
            "📝 Доступные команды:\n"
            "/new_post - Создать новый пост\n"
            "/my_posts - Список запланированных постов\n"
            "/cancel_post <ID> - Отменить пост (сменить статус)\n"
            "/delete_post <ID> - Полностью удалить пост из БД\n"
            "/check_permissions - Проверить права бота\n"
            "/help - Помощь\n\n"
            f"📢 Канал для публикации: {CHANNEL_ID}"
        )
    else:
        text = (
            "⚠️ ВНИМАНИЕ! БОТ НЕ НАСТРОЕН!\n\n"
            f"❌ Проблема:\n{result}\n\n"
            "🔧 Что делать:\n"
            "1. Добавьте бота в канал как администратора\n"
            "2. Дайте право 'Публикация сообщений'\n"
            "3. После настройки нажмите /check_permissions\n\n"
            "Бот будет ждать правильной настройки."
        )
    bot.reply_to(message, text)

@bot.message_handler(commands=['check_permissions'])
def cmd_check_permissions(message):
    msg = bot.send_message(message.chat.id, "🔍 Проверяю права бота в канале...")
    success, result = check_bot_permissions_and_notify()
    if success:
        bot.edit_message_text(
            "✅ Права проверены успешно!\n\n"
            "Бот является администратором канала и может публиковать сообщения.\n"
            "Вы можете создавать посты командой /new_post",
            message.chat.id, msg.message_id
        )
    else:
        bot.edit_message_text(
            f"❌ Обнаружены проблемы с правами!\n\n{result}",
            message.chat.id, msg.message_id
        )

@bot.message_handler(commands=['help'])
def cmd_help(message):
    register_admin(message.chat.id, message.from_user.username)
    success, result = check_bot_permissions_and_notify()
    
    if success:
        text = (
            "🤖 Бот для автоматической публикации в Telegram канал\n\n"
            "📝 Доступные команды:\n"
            "/new_post - Создать новый пост\n"
            "/my_posts - Список запланированных постов\n"
            "/cancel_post <ID> - Отменить пост (сменить статус)\n"
            "/delete_post <ID> - Полностью удалить пост из БД\n"
            "/check_permissions - Проверить права бота\n"
            "/help - Помощь\n\n"
            "📢 Канал для публикации: " + CHANNEL_ID + "\n\n"
            "💡 Пример создания поста:\n"
            "1. Напишите текст\n"
            "2. Добавьте фото/видео\n"
            "3. Настройте кнопки (опционально)\n"
            "4. Укажите время публикации"
        )
    else:
        text = (
            "⚠️ Бот не настроен!\n\n"
            "🔧 Что нужно сделать:\n"
            "1. Добавьте бота в канал как администратора\n"
            "2. Дайте право 'Публикация сообщений'\n"
            "3. После настройки нажмите /check_permissions"
        )
    bot.reply_to(message, text)

@bot.message_handler(commands=['new_post'])
def cmd_new_post(message):
    user_id = message.from_user.id
    user_temp_data[user_id] = {'step': 'text', 'data': {}}
    bot.reply_to(message, 
        "📝 Введите текст поста (можно использовать HTML разметку):\n\n")

@bot.message_handler(commands=['my_posts'])
def cmd_my_posts(message):
    posts = get_all_scheduled_posts()
    if not posts:
        bot.reply_to(message, "📭 Нет запланированных постов.")
        return
    text = "📅 Ваши запланированные посты:\n\n"
    for p in posts:
        text += f"ID: {p['id']} | Время: {p['publish_time']} | {p['text']}\n"
    text += "\nДля отмены используйте /cancel_post <ID>\nДля полного удаления /delete_post <ID>"
    bot.reply_to(message, text)

@bot.message_handler(commands=['cancel_post'])
def cmd_cancel_post(message):
    args = message.text.split()
    if len(args) != 2 or not args[1].isdigit():
        bot.reply_to(message, "❌ Используйте: /cancel_post <ID_поста>")
        return
    post_id = int(args[1])
    if cancel_post(post_id):
        bot.reply_to(message, f"✅ Пост {post_id} отменён (статус cancelled).")
    else:
        bot.reply_to(message, f"❌ Пост {post_id} не найден или уже опубликован.")

@bot.message_handler(commands=['delete_post'])
def cmd_delete_post(message):
    args = message.text.split()
    if len(args) != 2 or not args[1].isdigit():
        bot.reply_to(message, "❌ Используйте: /delete_post <ID_поста>")
        return
    post_id = int(args[1])
    if delete_post_by_id(post_id):
        bot.reply_to(message, f"✅ Пост {post_id} полностью удалён из базы данных.")
    else:
        bot.reply_to(message, f"❌ Пост {post_id} не найден, уже опубликован или уже удалён.")

# шаги создания поста
@bot.message_handler(func=lambda message: message.from_user.id in user_temp_data and user_temp_data[message.from_user.id]['step'] == 'text')
def process_text(message):
    user_id = message.from_user.id
    if message.text == '/skip':
        user_temp_data[user_id]['data']['text'] = None
    else:
        user_temp_data[user_id]['data']['text'] = message.text
    
    user_temp_data[user_id]['step'] = 'media'
    bot.reply_to(message, 
        "🖼 Теперь отправьте медиа файлы (фото, видео, документ).\n\n"
        "Можно отправлять файлы по одному, они будут собраны в альбом.\n"
        "Если отправляете несколько файлов одним альбомом – бот соберёт их автоматически.\n"
        "После завершения отправки нажмите /done\n"
        "Если медиа не нужны - нажмите /skip")

@bot.message_handler(content_types=['photo', 'video', 'document'], func=lambda message: message.from_user.id in user_temp_data and user_temp_data[message.from_user.id]['step'] == 'media')
def process_media(message):
    user_id = message.from_user.id
    
    # Если сообщение является частью альбома
    if message.media_group_id:
        mgid = message.media_group_id
        if user_id not in pending_albums:
            pending_albums[user_id] = {}
        if mgid not in pending_albums[user_id]:
            pending_albums[user_id][mgid] = []
        
        media_entry = None
        if message.photo:
            media_entry = {"type": "photo", "file_id": message.photo[-1].file_id}
        elif message.video:
            media_entry = {"type": "video", "file_id": message.video.file_id}
        elif message.document:
            media_entry = {"type": "document", "file_id": message.document.file_id}
        if media_entry:
            pending_albums[user_id][mgid].append(media_entry)
        
        bot.reply_to(message, f"📸 Файл добавлен в альбом (всего в альбоме: {len(pending_albums[user_id][mgid])}).\nКогда закончите отправку файлов для этого альбома, нажмите /done.")
        return
    
    # Обработка одиночных файлов
    media_entry = None
    if message.photo:
        media_entry = {"type": "photo", "file_id": message.photo[-1].file_id}
    elif message.video:
        media_entry = {"type": "video", "file_id": message.video.file_id}
    elif message.document:
        media_entry = {"type": "document", "file_id": message.document.file_id}
    else:
        bot.reply_to(message, "❌ Неподдерживаемый тип файла. Отправьте фото, видео или документ.")
        return
    
    if 'media' not in user_temp_data[user_id]['data']:
        user_temp_data[user_id]['data']['media'] = []
    
    user_temp_data[user_id]['data']['media'].append(media_entry)
    logger.info(f"Пользователь {user_id} добавил {media_entry['type']}, всего {len(user_temp_data[user_id]['data']['media'])}")
    bot.reply_to(message, 
        f"✅ Файл добавлен. Всего: {len(user_temp_data[user_id]['data']['media'])}\n"
        "Отправьте ещё или нажмите /done для завершения.")

@bot.message_handler(func=lambda message: message.from_user.id in user_temp_data and user_temp_data[message.from_user.id]['step'] == 'media' and message.text == '/done')
def process_media_done(message):
    user_id = message.from_user.id
    # Добавляем все накопленные альбомы
    if user_id in pending_albums:
        for mgid, media_list in pending_albums[user_id].items():
            if 'media' not in user_temp_data[user_id]['data']:
                user_temp_data[user_id]['data']['media'] = []
            user_temp_data[user_id]['data']['media'].extend(media_list)
            logger.info(f"Альбом {mgid} добавлен при /done, всего медиа: {len(user_temp_data[user_id]['data']['media'])}")
        pending_albums.pop(user_id, None)
    
    if 'media' not in user_temp_data[user_id]['data'] or not user_temp_data[user_id]['data']['media']:
        bot.reply_to(message, "❌ Вы не отправили ни одного файла. Используйте /skip или отправьте файлы.")
        return
    
    user_temp_data[user_id]['step'] = 'buttons'
    bot.reply_to(message,
        "🔘 Теперь настройте инлайн-кнопки.\n\n"
        "Отправьте JSON массив кнопок, например:\n"
        '[{"text":"Сайт","url":"https://example.com"}]\n\n'
        "Или /skip чтобы оставить без кнопок.")

@bot.message_handler(func=lambda message: message.from_user.id in user_temp_data and user_temp_data[message.from_user.id]['step'] == 'media' and message.text == '/skip')
def process_media_skip(message):
    user_id = message.from_user.id
    pending_albums.pop(user_id, None)
    user_temp_data[user_id]['data']['media'] = []
    user_temp_data[user_id]['step'] = 'buttons'
    bot.reply_to(message,
        "🔘 Теперь настройте инлайн-кнопки.\n\n"
        "Отправьте JSON массив кнопок, например:\n"
        '[{"text":"Сайт","url":"https://example.com"}]\n\n'
        "Или /skip чтобы оставить без кнопок.")

@bot.message_handler(func=lambda message: message.from_user.id in user_temp_data and user_temp_data[message.from_user.id]['step'] == 'buttons')
def process_buttons(message):
    user_id = message.from_user.id
    
    if message.text == '/skip':
        user_temp_data[user_id]['data']['reply_markup'] = None
        user_temp_data[user_id]['step'] = 'time'
        bot.reply_to(message,
            "⏰ Укажите время публикации.\n\n"
            "Форматы:\n"
            "• Абсолютное: 2025-12-31 23:59\n"
            "• Относительное (минуты): 60\n\n"
            "Время должно быть в будущем.")
        return
    
    try:
        buttons = json.loads(message.text)
        if not isinstance(buttons, list):
            raise ValueError("Не массив")
        # Проверка структуры
        for btn in buttons:
            if 'text' not in btn or 'url' not in btn:
                raise ValueError("Нет text или url")
        
        user_temp_data[user_id]['data']['reply_markup'] = {
            'inline_keyboard': [[{'text': btn['text'], 'url': btn['url']} for btn in buttons]]
        }
        user_temp_data[user_id]['step'] = 'time'
        bot.reply_to(message,
            "⏰ Укажите время публикации.\n\n"
            "Форматы:\n"
            "• Абсолютное: 2025-12-31 23:59\n"
            "• Относительное (минуты): 60\n\n"
            "Время должно быть в будущем.")
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка в формате кнопок: {e}\nПопробуйте ещё раз или /skip")

@bot.message_handler(func=lambda message: message.from_user.id in user_temp_data and user_temp_data[message.from_user.id]['step'] == 'time')
def process_time(message):
    user_id = message.from_user.id
    text = message.text.strip()
    
    publish_time = None
    try:
        publish_time = datetime.strptime(text, "%Y-%m-%d %H:%M")
        if publish_time <= datetime.now():
            bot.reply_to(message, "❌ Время должно быть в будущем!")
            return
    except:
        try:
            minutes = int(text)
            if minutes <= 0:
                bot.reply_to(message, "❌ Количество минут должно быть положительным!")
                return
            publish_time = datetime.now() + timedelta(minutes=minutes)
        except:
            bot.reply_to(message, "❌ Неверный формат времени!\n\nИспользуйте:\n- 2025-12-31 23:59\n- 60 (через 60 минут)")
            return
    
    data = user_temp_data[user_id]['data']
    post_id = add_scheduled_post(
        publish_time=publish_time,
        channel_id=CHANNEL_ID,
        text=data.get('text'),
        media_list=data.get('media'),
        reply_markup=data.get('reply_markup')
    )
    
    del user_temp_data[user_id]
    pending_albums.pop(user_id, None)
    
    bot.reply_to(message,
        f"✅ Пост запланирован!\n\n"
        f"📝 ID: {post_id}\n"
        f"⏰ Время публикации: {publish_time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"📢 Канал: {CHANNEL_ID}")

# запускаем планировщик который каждые 10 секунд проверяет подошло ли время публикации для какого-то запланированного поста
def start_scheduler():
    scheduler.add_job(check_and_publish, 'interval', seconds=10, id='publish_check', max_instances=1)
    scheduler.start()
    logger.info("Планировщик запущен (проверка каждые 10 секунд)")

# основнойй запуск бота
def main():
    print("=" * 50)
    print("🤖 ЗАПУСК БОТА ДЛЯ ПУБЛИКАЦИИ В КАНАЛ")
    print("=" * 50)
    
    init_db()
    
    # Загружаем сохранённого администратора
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    c.execute("SELECT chat_id FROM admins LIMIT 1")
    row = c.fetchone()
    conn.close()
    global ADMIN_CHAT_ID
    if row:
        ADMIN_CHAT_ID = row[0]
        logger.info(f"Загружен администратор: {ADMIN_CHAT_ID}")
    
    print("\n✅ БАЗА ДАННЫХ ИНИЦИАЛИЗИРОВАНА")
    print("⏰ ЗАПУСК ПЛАНИРОВЩИКА...")
    start_scheduler()
    
    print("\n✅ БОТ ЗАПУЩЕН!")
    print(f"📢 Канал для публикации: {CHANNEL_ID}")
    print("💡 Ошибки будут отправлены администратору в Telegram")
    print("=" * 50)
    
    try:
        bot.infinity_polling()
    except KeyboardInterrupt:
        print("\n\n👋 Бот остановлен пользователем")
        scheduler.shutdown()
        return 0
    except Exception as e:
        print(f"\n❌ Критическая ошибка: {e}")
        scheduler.shutdown()
        return 1

if __name__ == '__main__':
    sys.exit(main())