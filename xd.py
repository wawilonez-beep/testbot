import os
import telebot
import requests
import logging
import time
import hashlib
import subprocess
import json
from collections import defaultdict
from urllib.parse import urlparse
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = "8415954290:AAHerBWqwi86xWH6U-YC4PpXIgVTjFgzoCQ"
bot = telebot.TeleBot(BOT_TOKEN)

# ID администратора (твой ID)
ADMIN_ID = 1636619181

# Статистика
STATS_FILE = 'bot_stats.json'
user_stats = defaultdict(lambda: {'first_seen': None, 'last_seen': None, 'requests': 0})
active_users = set()
bot_start_time = time.time()


def load_stats():
    global user_stats
    try:
        if os.path.exists(STATS_FILE):
            with open(STATS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                user_stats.update(data)
    except Exception as e:
        logger.error(f"Ошибка загрузки статистики: {e}")


def save_stats():
    try:
        with open(STATS_FILE, 'w', encoding='utf-8') as f:
            json.dump(dict(user_stats), f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения статистики: {e}")


def update_user_stats(user_id):
    now = time.time()
    if user_id not in user_stats:
        user_stats[user_id]['first_seen'] = now
    user_stats[user_id]['last_seen'] = now
    user_stats[user_id]['requests'] += 1
    active_users.add(user_id)
    save_stats()


def cleanup_active_users():
    global active_users
    current_time = time.time()
    active_users = {uid for uid in active_users
                    if current_time - user_stats.get(uid, {}).get('last_seen', 0) < 300}


if not os.path.exists('temp_videos'):
    os.makedirs('temp_videos')
if not os.path.exists('temp_images'):
    os.makedirs('temp_images')
if not os.path.exists('temp_audio'):
    os.makedirs('temp_audio')

MAX_DOWNLOAD_SIZE = 500 * 1024 * 1024
user_data = {}


def get_url_hash(url):
    return hashlib.md5(url.encode()).hexdigest()[:10]


def check_ffmpeg():
    try:
        result = subprocess.run(['ffmpeg.exe', '-version'],
                                capture_output=True, text=True, timeout=5)
        return result.returncode == 0
    except:
        return False


def split_video_for_telegram(video_path, max_size_mb=45):
    try:
        cmd = [
            'ffprobe', '-v', 'quiet', '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1', video_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)

        if result.returncode != 0:
            return [video_path]

        duration = float(result.stdout.strip())
        file_size = os.path.getsize(video_path)
        file_size_mb = file_size / (1024 * 1024)

        if file_size_mb <= max_size_mb:
            return [video_path]

        num_parts = max(2, int(file_size_mb / max_size_mb) + 1)
        part_duration = duration / num_parts

        logger.info(f"Разделяю видео на {num_parts} частей")

        parts = []
        for i in range(num_parts):
            start_time = i * part_duration
            part_filename = f"{video_path}_part{i + 1}.mp4"

            cmd = [
                'ffmpeg', '-i', video_path,
                '-ss', str(start_time),
                '-t', str(part_duration),
                '-c', 'copy',
                '-avoid_negative_ts', 'make_zero',
                '-y',
                part_filename
            ]

            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if result.returncode == 0 and os.path.exists(part_filename):
                parts.append(part_filename)

        return parts

    except Exception as e:
        logger.error(f"Ошибка разделения видео: {e}")
        return [video_path]


def download_tiktok_content(tiktok_url, chat_id):
    try:
        status_msg = bot.send_message(chat_id, "🔍 Анализирую TikTok контент...")
        api_url = f"https://www.tikwm.com/api/?url={tiktok_url}"

        bot.edit_message_text("🔄 Получаю информацию...", chat_id, status_msg.message_id)

        response = requests.get(api_url, timeout=30)
        if response.status_code == 200:
            data = response.json()

            if data.get('code') == 0 and 'data' in data:
                video_data = data['data']
                images = video_data.get('images')
                music_info = video_data.get('music_info', {})

                if images:
                    bot.edit_message_text("📸 Обнаружено фото-видео...", chat_id, status_msg.message_id)
                    return download_tiktok_slideshow(video_data, chat_id, status_msg)
                else:
                    bot.edit_message_text("🎬 Обнаружено видео...", chat_id, status_msg.message_id)
                    return download_tiktok_video(video_data, chat_id, status_msg)
            else:
                bot.edit_message_text("❌ Контент не найден", chat_id, status_msg.message_id)
                time.sleep(2)
                bot.delete_message(chat_id, status_msg.message_id)
        else:
            bot.edit_message_text("❌ Сервис недоступен", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)

    except Exception as e:
        logger.error(f"Ошибка: {e}")
        try:
            bot.edit_message_text("❌ Ошибка при загрузке", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)
        except:
            pass

    return False


def download_tiktok_slideshow(video_data, chat_id, status_msg):
    downloaded_images = []
    audio_file = None

    try:
        images = video_data.get('images', [])
        music_info = video_data.get('music_info', {})
        title = video_data.get('title', 'TikTok Slideshow')

        if not images:
            bot.edit_message_text("❌ Не найдены изображения", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)
            return False

        bot.edit_message_text(f"📸 Скачиваю {len(images)} фото...", chat_id, status_msg.message_id)

        for i, image_url in enumerate(images):
            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                    'Referer': 'https://www.tiktok.com/'
                }

                response = requests.get(image_url, headers=headers, stream=True, timeout=30)
                if response.status_code == 200:
                    filename = f"temp_images/image_{i}_{int(time.time())}.jpg"

                    with open(filename, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=8192):
                            if chunk:
                                f.write(chunk)

                    downloaded_images.append(filename)
                    logger.info(f"Скачано фото {i + 1}/{len(images)}")

            except Exception as e:
                logger.error(f"Ошибка скачивания фото {i}: {e}")

        if not downloaded_images:
            bot.edit_message_text("❌ Не удалось скачать фото", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)
            return False

        if music_info and music_info.get('play'):
            bot.edit_message_text("🎵 Скачиваю звук...", chat_id, status_msg.message_id)

            try:
                audio_url = music_info['play']
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                    'Referer': 'https://www.tiktok.com/'
                }

                response = requests.get(audio_url, headers=headers, stream=True, timeout=30)
                if response.status_code == 200:
                    audio_file = f"temp_audio/audio_{int(time.time())}.mp3"

                    with open(audio_file, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=8192):
                            if chunk:
                                f.write(chunk)

                    logger.info("Скачан аудиофайл")
            except Exception as e:
                logger.error(f"Ошибка скачивания аудио: {e}")

        bot.edit_message_text("📤 Отправляю контент...", chat_id, status_msg.message_id)

        try:
            if len(downloaded_images) == 1:
                with open(downloaded_images[0], 'rb') as img_file:
                    bot.send_photo(chat_id, img_file)
            else:
                media_group = []
                for i, img_path in enumerate(downloaded_images):
                    with open(img_path, 'rb') as img_file:
                        media_group.append(telebot.types.InputMediaPhoto(img_file))

                bot.send_media_group(chat_id, media_group)
        except Exception as e:
            logger.error(f"Ошибка отправки фото: {e}")
            for img_path in downloaded_images:
                try:
                    with open(img_path, 'rb') as img_file:
                        bot.send_photo(chat_id, img_file)
                except Exception as e:
                    logger.error(f"Ошибка отправки отдельного фото: {e}")

        if audio_file and os.path.exists(audio_file):
            try:
                with open(audio_file, 'rb') as audio_data:
                    bot.send_audio(chat_id, audio_data)
            except Exception as e:
                logger.error(f"Ошибка отправки аудио: {e}")

        bot.delete_message(chat_id, status_msg.message_id)
        return True

    except Exception as e:
        logger.error(f"Ошибка обработки slideshow: {e}")
        try:
            bot.edit_message_text("❌ Ошибка при обработке фото-видео", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)
        except:
            pass

        return False
    finally:
        for img_file in downloaded_images:
            if os.path.exists(img_file):
                try:
                    os.remove(img_file)
                except:
                    pass
        if audio_file and os.path.exists(audio_file):
            try:
                os.remove(audio_file)
            except:
                pass


def download_tiktok_video(video_data, chat_id, status_msg):
    try:
        video_url = video_data.get('play')
        music_info = video_data.get('music_info', {})
        title = video_data.get('title', 'TikTok Video')

        if not video_url:
            bot.edit_message_text("❌ Не найдено видео", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)
            return False

        bot.edit_message_text("📥 Скачиваю видео...", chat_id, status_msg.message_id)

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'https://www.tiktok.com/'
        }

        video_response = requests.get(video_url, headers=headers, stream=True, timeout=60)

        if video_response.status_code == 200:
            filename = f"temp_videos/tiktok_{int(time.time())}.mp4"

            file_size = 0
            with open(filename, 'wb') as f:
                for chunk in video_response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        file_size += len(chunk)
                        if file_size > MAX_DOWNLOAD_SIZE:
                            f.close()
                            os.remove(filename)
                            bot.edit_message_text("❌ Видео слишком большое для скачивания", chat_id,
                                                  status_msg.message_id)
                            time.sleep(2)
                            bot.delete_message(chat_id, status_msg.message_id)
                            return False

            if file_size == 0:
                os.remove(filename)
                bot.edit_message_text("❌ Файл пустой", chat_id, status_msg.message_id)
                time.sleep(2)
                bot.delete_message(chat_id, status_msg.message_id)
                return False

            final_size = os.path.getsize(filename)
            final_size_mb = final_size / (1024 * 1024)

            bot.edit_message_text(f"📤 Отправляю видео ({final_size_mb:.1f}MB)...", chat_id, status_msg.message_id)

            try:
                with open(filename, 'rb') as video_file:
                    bot.send_video(chat_id, video_file, caption=title)

                os.remove(filename)
                bot.delete_message(chat_id, status_msg.message_id)
                return True
            except Exception as e:
                logger.error(f"Ошибка отправки: {e}")
                bot.edit_message_text("❌ Ошибка при отправке видео", chat_id, status_msg.message_id)
                time.sleep(2)
                bot.delete_message(chat_id, status_msg.message_id)
                return False

        else:
            bot.edit_message_text("❌ Ошибка при скачивании видео", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)

    except Exception as e:
        logger.error(f"Ошибка обработки видео: {e}")
        try:
            bot.edit_message_text("❌ Ошибка при загрузке видео", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)
        except:
            pass

    return False


def get_youtube_quality_buttons(url, chat_id):
    try:
        import yt_dlp

        status_msg = bot.send_message(chat_id, "📊 Получаю информацию о качестве...")

        has_ffmpeg = check_ffmpeg()

        # Улучшенные настройки для обхода блокировок
        ydl_opts = {
            'quiet': True,
            'no_warnings': False,
            'extract_flat': False,
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': '*/*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Referer': 'https://www.youtube.com/',
            },
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            title = info.get('title', 'YouTube Video')
            duration = info.get('duration', 0)

            url_hash = get_url_hash(url)
            user_data[url_hash] = {
                'url': url,
                'title': title,
                'timestamp': time.time()
            }

            keyboard = InlineKeyboardMarkup(row_width=2)
            quality_buttons = []

            all_qualities = [
                {'format': 'best[height<=360]', 'name': '360p', 'desc': '🎥 360p'},
                {'format': 'best[height<=720]', 'name': '720p', 'desc': '🎥 720p'},
                {'format': 'best[height<=1080]', 'name': '1080p', 'desc': '🎥 1080p'},
                {'format': 'best', 'name': 'Максимальное', 'desc': '🎥 Максимальное качество'},
            ]

            for quality in all_qualities:
                quality_buttons.append(
                    InlineKeyboardButton(
                        quality['desc'],
                        callback_data=f"qual:{url_hash}:{quality['format']}"
                    )
                )

            if has_ffmpeg:
                quality_buttons.append(
                    InlineKeyboardButton(
                        "🎵 MP3 (Аудио)",
                        callback_data=f"mp3:{url_hash}"
                    )
                )
            else:
                quality_buttons.append(
                    InlineKeyboardButton(
                        "🎵 MP3 (требует ffmpeg)",
                        callback_data=f"no_ffmpeg"
                    )
                )

            for i in range(0, len(quality_buttons), 2):
                if i + 1 < len(quality_buttons):
                    keyboard.add(quality_buttons[i], quality_buttons[i + 1])
                else:
                    keyboard.add(quality_buttons[i])

            bot.delete_message(chat_id, status_msg.message_id)

            message_text = f"🎬 *{title}*\n"
            if duration > 0:
                minutes = duration // 60
                seconds = duration % 60
                message_text += f"⏱ Длительность: {minutes}:{seconds:02d}\n"

            message_text += "\n📹 Выберите качество:"

            bot.send_message(chat_id, message_text, reply_markup=keyboard, parse_mode='Markdown')
            return True

    except Exception as e:
        logger.error(f"Ошибка получения качества: {e}")
        try:
            bot.delete_message(chat_id, status_msg.message_id)
            bot.send_message(chat_id, "❌ Не удалось получить информацию о видео")
        except:
            pass

    return False


def download_youtube_video(url, chat_id, quality='best[height<=360]'):
    """Скачивание YouTube видео с улучшенными настройками"""
    try:
        import yt_dlp

        status_msg = bot.send_message(chat_id, "📥 Начинаю загрузку...")

        # Улучшенные настройки для обхода блокировок
        ydl_opts = {
            'outtmpl': 'temp_videos/youtube_%(title)s.%(ext)s',
            'format': quality,
            'quiet': False,
            'no_warnings': False,
            'extract_flat': False,
            'noplaylist': True,
            'continuedl': True,
            'noprogress': False,

            # Улучшенные настройки для обхода блокировок
            'retries': 15,
            'fragment_retries': 15,
            'skip_unavailable_fragments': True,
            'extractor_args': {
                'youtube': {
                    'player_client': ['android', 'web'],
                    'player_skip': ['configs', 'webpage']
                }
            },
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-us,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Accept-Charset': 'ISO-8859-1,utf-8;q=0.7,*;q=0.7',
                'Connection': 'keep-alive',
                'Referer': 'https://www.youtube.com/',
            },
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            title = info.get('title', 'video')

            bot.edit_message_text(f"📥 Загружаю: {title[:50]}", chat_id, status_msg.message_id)

            # Скачиваем видео
            try:
                ydl.download([url])
            except Exception as download_error:
                logger.error(f"Ошибка скачивания: {download_error}")

                # Пробуем альтернативный способ
                bot.edit_message_text("🔄 Пробую альтернативный способ...", chat_id, status_msg.message_id)

                # Используем более простые настройки
                ydl_opts_simple = {
                    'outtmpl': 'temp_videos/youtube_%(title)s.%(ext)s',
                    'format': 'best[height<=720]',
                    'quiet': False,
                    'retries': 10,
                }

                try:
                    with yt_dlp.YoutubeDL(ydl_opts_simple) as ydl_simple:
                        ydl_simple.download([url])
                except Exception as e2:
                    logger.error(f"Ошибка альтернативного скачивания: {e2}")
                    bot.edit_message_text("❌ Не удалось скачать видео с YouTube", chat_id, status_msg.message_id)
                    return False

            # Ищем скачанный файл
            downloaded_files = []
            for file in os.listdir('temp_videos'):
                if file.startswith('youtube_') and any(file.endswith(ext) for ext in ['.mp4', '.webm', '.mkv']):
                    filename = os.path.join('temp_videos', file)
                    file_size = os.path.getsize(filename)

                    if file_size > 102400:
                        downloaded_files.append((filename, file_size))

            if downloaded_files:
                filename, file_size = max(downloaded_files, key=lambda x: x[1])
                file_size_mb = file_size / (1024 * 1024)

                if file_size_mb <= 50:
                    bot.edit_message_text(f"✅ Видео скачано! ({file_size_mb:.1f}MB)\n📤 Отправляю...", chat_id,
                                          status_msg.message_id)

                    try:
                        with open(filename, 'rb') as video_file:
                            bot.send_video(
                                chat_id,
                                video_file,
                                caption=f"🎬 {title}",
                                timeout=120
                            )

                        os.remove(filename)
                        bot.delete_message(chat_id, status_msg.message_id)
                        return True

                    except Exception as send_error:
                        logger.error(f"Ошибка отправки: {send_error}")
                        bot.edit_message_text("❌ Ошибка при отправке видео", chat_id, status_msg.message_id)
                        time.sleep(2)
                        bot.delete_message(chat_id, status_msg.message_id)
                        return False

                else:
                    bot.edit_message_text(
                        f"✅ Видео скачано! ({file_size_mb:.1f}MB)\n\n"
                        f"⚠️ *Видео слишком большое для Telegram* (лимит: 50MB)\n\n"
                        f"📋 *Доступные варианты:*\n"
                        f"• 📥 Скачать напрямую с YouTube\n"
                        f"• 🎬 Получить видео частями\n"
                        f"• 🎵 Только аудио (MP3)",
                        chat_id,
                        status_msg.message_id
                    )

                    keyboard = InlineKeyboardMarkup(row_width=1)
                    file_hash = hashlib.md5(filename.encode()).hexdigest()[:10]
                    user_data[file_hash] = {
                        'filename': filename,
                        'title': title,
                        'url': url,
                        'timestamp': time.time()
                    }

                    keyboard.add(
                        InlineKeyboardButton("📥 Скачать с YouTube", url=url),
                        InlineKeyboardButton("🎬 Разделить на части", callback_data=f"split:{file_hash}"),
                        InlineKeyboardButton("🎵 Конвертировать в MP3", callback_data=f"convert_mp3:{file_hash}")
                    )

                    bot.send_message(chat_id, "Выберите действие:", reply_markup=keyboard)
                    return True

            else:
                bot.edit_message_text("❌ Не удалось скачать видео", chat_id, status_msg.message_id)
                time.sleep(2)
                bot.delete_message(chat_id, status_msg.message_id)
                return False

    except Exception as e:
        logger.error(f"Ошибка YouTube: {e}")
        try:
            bot.delete_message(chat_id, status_msg.message_id)
            bot.send_message(chat_id, f"❌ Ошибка при скачивании видео")
        except:
            pass

    return False


def download_youtube_mp3(url, chat_id):
    """Скачивание YouTube видео в MP3 с улучшенными настройками"""
    try:
        import yt_dlp

        status_msg = bot.send_message(chat_id, "🎵 Конвертирую в MP3...")

        # Улучшенные настройки для MP3
        ydl_opts = {
            'outtmpl': 'temp_audio/audio.%(ext)s',
            'format': 'bestaudio/best',
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            }],
            'quiet': False,
            'retries': 15,
            'fragment_retries': 15,
            'extractor_args': {
                'youtube': {
                    'player_client': ['android', 'web'],
                }
            },
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': '*/*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Referer': 'https://www.youtube.com/',
            },
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            title = info.get('title', 'audio')[:50]

            bot.edit_message_text(f"🎵 Загружаю: {title}", chat_id, status_msg.message_id)

            try:
                ydl.download([url])
            except Exception as download_error:
                logger.error(f"Ошибка скачивания MP3: {download_error}")

                # Пробуем простой способ
                bot.edit_message_text("🔄 Пробую альтернативный способ...", chat_id, status_msg.message_id)

                ydl_opts_simple = {
                    'outtmpl': 'temp_audio/audio.%(ext)s',
                    'format': 'bestaudio/best',
                    'postprocessors': [{
                        'key': 'FFmpegExtractAudio',
                        'preferredcodec': 'mp3',
                    }],
                    'retries': 10,
                }

                try:
                    with yt_dlp.YoutubeDL(ydl_opts_simple) as ydl_simple:
                        ydl_simple.download([url])
                except Exception as e2:
                    logger.error(f"Ошибка альтернативного MP3: {e2}")
                    bot.edit_message_text("❌ Не удалось скачать аудио с YouTube", chat_id, status_msg.message_id)
                    return False

            # Ищем MP3 файл
            for file in os.listdir('temp_audio'):
                if file.startswith('audio.') and file.endswith('.mp3'):
                    filename = os.path.join('temp_audio', file)

                    file_size = os.path.getsize(filename)
                    if file_size < 10240:
                        os.remove(filename)
                        continue

                    bot.edit_message_text("📤 Отправляю аудио...", chat_id, status_msg.message_id)

                    try:
                        with open(filename, 'rb') as audio_file:
                            bot.send_audio(chat_id, audio_file, title=title)

                        os.remove(filename)
                        bot.delete_message(chat_id, status_msg.message_id)
                        return True
                    except Exception as e:
                        logger.error(f"Ошибка отправки аудио: {e}")
                        os.remove(filename)
                        raise e

            bot.edit_message_text("❌ Не удалось конвертировать в MP3", chat_id, status_msg.message_id)
            time.sleep(2)
            bot.delete_message(chat_id, status_msg.message_id)

    except Exception as e:
        logger.error(f"Ошибка MP3: {e}")
        try:
            bot.delete_message(chat_id, status_msg.message_id)
            bot.send_message(chat_id, "❌ Ошибка при конвертации в MP3")
        except:
            pass

    return False


@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    try:
        chat_id = call.message.chat.id
        data = call.data

        if data == "no_ffmpeg":
            bot.answer_callback_query(call.id, "⚠️ Установите ffmpeg для MP3 и HD качества")
            return

        if data.startswith('qual:'):
            parts = data.split(':')
            url_hash = parts[1]
            quality = parts[2]

            if url_hash in user_data:
                url = user_data[url_hash]['url']
                bot.answer_callback_query(call.id, "🎥 Загружаю видео...")
                bot.delete_message(chat_id, call.message.message_id)
                download_youtube_video(url, chat_id, quality)
            else:
                bot.answer_callback_query(call.id, "❌ Ссылка устарела")

        elif data.startswith('mp3:'):
            url_hash = data.split(':')[1]

            if url_hash in user_data:
                url = user_data[url_hash]['url']
                bot.answer_callback_query(call.id, "🎵 Конвертирую в MP3...")
                bot.delete_message(chat_id, call.message.message_id)
                download_youtube_mp3(url, chat_id)
            else:
                bot.answer_callback_query(call.id, "❌ Ссылка устарела")

        elif data.startswith('split:'):
            file_hash = data.split(':')[1]

            if file_hash in user_data:
                file_info = user_data[file_hash]
                filename = file_info['filename']
                title = file_info['title']

                bot.answer_callback_query(call.id, "🎬 Разделяю видео на части...")
                bot.delete_message(chat_id, call.message.message_id)

                status_msg = bot.send_message(chat_id, "🎬 Разделяю видео на части...")
                parts = split_video_for_telegram(filename)

                for i, part_path in enumerate(parts):
                    part_size = os.path.getsize(part_path) / (1024 * 1024)
                    bot.edit_message_text(f"📤 Отправляю часть {i + 1}/{len(parts)} ({part_size:.1f}MB)...", chat_id,
                                          status_msg.message_id)

                    with open(part_path, 'rb') as part_file:
                        bot.send_video(
                            chat_id,
                            part_file,
                            caption=f"🎬 {title} (Часть {i + 1}/{len(parts)})",
                            timeout=120
                        )

                    if part_path != filename:
                        os.remove(part_path)

                if os.path.exists(filename):
                    os.remove(filename)

                bot.delete_message(chat_id, status_msg.message_id)
                del user_data[file_hash]

            else:
                bot.answer_callback_query(call.id, "❌ Файл устарел")

        elif data.startswith('convert_mp3:'):
            file_hash = data.split(':')[1]

            if file_hash in user_data:
                file_info = user_data[file_hash]
                filename = file_info['filename']
                title = file_info['title']

                bot.answer_callback_query(call.id, "🎵 Конвертирую в MP3...")
                bot.delete_message(chat_id, call.message.message_id)

                status_msg = bot.send_message(chat_id, "🎵 Конвертирую в MP3...")

                try:
                    mp3_filename = f"temp_audio/{hashlib.md5(title.encode()).hexdigest()}.mp3"

                    cmd = [
                        'ffmpeg', '-i', filename,
                        '-q:a', '0',
                        '-map', 'a',
                        mp3_filename,
                        '-y'
                    ]

                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

                    if result.returncode == 0 and os.path.exists(mp3_filename):
                        with open(mp3_filename, 'rb') as audio_file:
                            bot.send_audio(
                                chat_id,
                                audio_file,
                                title=title,
                                timeout=120
                            )

                        os.remove(mp3_filename)
                        bot.delete_message(chat_id, status_msg.message_id)
                    else:
                        bot.edit_message_text("❌ Ошибка конвертации в MP3", chat_id, status_msg.message_id)

                    if os.path.exists(filename):
                        os.remove(filename)

                    del user_data[file_hash]

                except Exception as e:
                    logger.error(f"Ошибка конвертации: {e}")
                    bot.edit_message_text("❌ Ошибка конвертации в MP3", chat_id, status_msg.message_id)

            else:
                bot.answer_callback_query(call.id, "❌ Файл устарел")

    except Exception as e:
        logger.error(f"Ошибка callback: {e}")
        bot.answer_callback_query(call.id, "❌ Произошла ошибка")


@bot.message_handler(commands=['start', 'help'])
def send_welcome(message):
    update_user_stats(message.from_user.id)

    has_ffmpeg = check_ffmpeg()

    welcome_text = """🤖 Universal Downloader Bot

📥 Поддерживаемые платформы:
• TikTok (видео и фото-видео)
• YouTube & YouTube Shorts (с выбором качества)
• Instagram, Twitter/X
• Facebook, VK, Twitch, Vimeo

🎯 Особенности:
• TikTok: автоматическое определение типа контента
• YouTube: выбор качества + MP3 конвертация
• Без водяных знаков
• Поддержка больших видео"""

    if not has_ffmpeg:
        welcome_text += "\n\n⚠️ *FFmpeg не установлен*"
        welcome_text += "\n• Установите ffmpeg для MP3 и HD качества"

    welcome_text += "\n\n⚡ Просто отправьте ссылку!"

    bot.reply_to(message, welcome_text, parse_mode='Markdown')


@bot.message_handler(commands=['stats', 'статистика'])
def show_stats(message):
    if message.from_user.id != ADMIN_ID:
        bot.reply_to(message, "❌ Эта команда только для администратора")
        return

    cleanup_active_users()

    total_users = len(user_stats)
    active_24h = len([uid for uid, data in user_stats.items()
                      if time.time() - data['last_seen'] < 24 * 3600])
    active_now = len(active_users)
    total_requests = sum(data['requests'] for data in user_stats.values())
    uptime = time.time() - bot_start_time

    top_users = sorted(user_stats.items(), key=lambda x: x[1]['requests'], reverse=True)[:5]
    top_users_text = "\n".join([f"• {uid}: {data['requests']} запросов" for uid, data in top_users])

    stats_text = f"""📊 *Статистика бота*

👥 *Пользователи:*
• Всего пользователей: {total_users}
• Активных за 24ч: {active_24h}
• Онлайн сейчас: {active_now}

📈 *Активность:*
• Всего запросов: {total_requests}
• В среднем на пользователя: {total_requests / max(1, total_users):.1f}

🏆 *Топ-5 пользователей:*
{top_users_text}

⏰ *Работа:*
• Аптайм: {uptime // 3600:.0f}ч {uptime % 3600 // 60:.0f}м
• Запущен: {time.strftime('%d.%m.%Y %H:%M', time.localtime(bot_start_time))}"""

    bot.reply_to(message, stats_text, parse_mode='Markdown')


@bot.message_handler(content_types=['text'])
def handle_message(message):
    update_user_stats(message.from_user.id)

    url = message.text.strip()

    if not url.startswith(('http://', 'https://')):
        bot.reply_to(message, "❌ Отправьте валидную ссылку")
        return

    if 'tiktok.com' in url:
        download_tiktok_content(url, message.chat.id)
    elif 'youtube.com' in url or 'youtu.be' in url:
        get_youtube_quality_buttons(url, message.chat.id)
    else:
        bot.send_message(message.chat.id, "❌ Эта платформа пока не поддерживается")


def cleanup_temp_files():
    try:
        current_time = time.time()
        for url_hash in list(user_data.keys()):
            if current_time - user_data[url_hash]['timestamp'] > 3600:
                del user_data[url_hash]

        for folder in ['temp_videos', 'temp_images', 'temp_audio']:
            if os.path.exists(folder):
                for filename in os.listdir(folder):
                    file_path = os.path.join(folder, filename)
                    if os.path.isfile(file_path):
                        try:
                            os.remove(file_path)
                        except:
                            pass
    except Exception as e:
        logger.error(f"Ошибка очистки: {e}")


if __name__ == "__main__":
    load_stats()

    has_ffmpeg = check_ffmpeg()
    print("🤖 Universal Downloader Bot запущен...")
    print(f"📊 Загружена статистика: {len(user_stats)} пользователей")
    print(f"📹 Максимальный размер скачивания: {MAX_DOWNLOAD_SIZE / (1024 * 1024):.0f}MB")
    if has_ffmpeg:
        print("✅ FFmpeg обнаружен - доступны MP3, HD качество")
    else:
        print("⚠️ FFmpeg не обнаружен - установите для полного функционала")
    cleanup_temp_files()
    bot.infinity_polling()