import telebot
from openai import OpenAI
from pypdf import PdfReader
import os
import io
import re
import base64
import threading
import time
from datetime import datetime, timezone, timedelta
from flask import Flask

# 1. إعداد الخادم الوهمي لمنصة Render
app = Flask(__name__)

@app.route('/')
def home():
    return "نولان يعمل الآن عبر OpenRouter بكامل ميزاته 24/7!"

# 2. جلب المفاتيح من بيئة الاستضافة
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()

# 3. إعداد اتصال OpenRouter و Telegram
client = OpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=OPENROUTER_API_KEY,
    timeout=60.0,
    default_headers={
        "HTTP-Referer": "https://render.com",
        "X-Title": "Nolan Telegram Bot"
    }
)
bot = telebot.TeleBot(TELEGRAM_TOKEN)

BOT_ID = None

def get_bot_id():
    global BOT_ID
    if BOT_ID is None:
        BOT_ID = bot.get_me().id
    return BOT_ID

def should_reply(message):
    """التحقق مما إذا كان يجب على البوت الرد على هذه الرسالة"""
    if message.chat.type == 'private':
        return True

    if message.chat.type in ['group', 'supergroup']:
        return (
            message.reply_to_message is not None
            and message.reply_to_message.from_user is not None
            and message.reply_to_message.from_user.id == get_bot_id()
        )

    return False

# --------------------------------------------------------
# إعدادات النماذج (جميعها مجانية لضمان عدم سحب أي رصيد)
# يمكنك التبديل بين النموذج الأساسي والبديل الأول متى شئت
# --------------------------------------------------------
PRIMARY_MODEL = "nvidia/nemotron-3.5-super-vl:free"
FALLBACK_MODELS = [
    "google/gemma-4-31b-it:free",
    "openrouter/free"
]

# شخصية البوت
MY_SYSTEM_PROMPT = """
أنت بوت ذكاء اصطناعي واسمك "نولان". 
تمت برمجتك بواسطة المبرمج ( حسين عدنان عبد الأمام ).
إذا سألك من صنعك، أخبره باسم مبرمجك . 
وأجب باللهجة العراقية, واستخدم الايموجيات في الردود عند الحاجة, ولا تجب بالتفصيل الا عندما يطلب منك ذالك
"""

# قاموس لحفظ سجل المحادثة لكل مستخدم (نحتفظ بآخر 20 رسالة لتوفير التوكنات والذاكرة)
user_chats = {}
MAX_HISTORY_MESSAGES = 20

def get_baghdad_time():
    """جلب التاريخ والوقت الحالي بدقة بتوقيت بغداد (UTC+3)"""
    baghdad_tz = timezone(timedelta(hours=3))
    now = datetime.now(baghdad_tz)
    return now.strftime("%Y-%m-%d | %I:%M %p")

def build_system_prompt():
    """دمج شخصية البوت مع التاريخ والوقت الحي"""
    return (
        f"{MY_SYSTEM_PROMPT}\n\n"
        f"معلومة زمنية دقيقة ومحدثة: التاريخ والوقت الحالي الآن في بغداد (العراق) هو: {get_baghdad_time()}.\n"
        f"اعتمد دائماً على هذا التاريخ كالوقت الحقيقي الحالي."
    )

def clean_reply_text(text):
    """تنظيف الرد من أي وسوم تفكير داخلية مثل <think>...</think> إن وُجدت"""
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    return cleaned.strip()

def send_to_openrouter(user_id, user_content, history_text=None):
    """إرسال الرسالة إلى OpenRouter مع نظام البديل التلقائي وحفظ الذاكرة"""
    history = user_chats.setdefault(user_id, [])

    messages = [{"role": "system", "content": build_system_prompt()}]
    messages.extend(history[-MAX_HISTORY_MESSAGES:])
    messages.append({"role": "user", "content": user_content})

    response = None
    try:
        # المحاولة الأساسية مع سلسلة البدائل التلقائية داخل OpenRouter
        response = client.chat.completions.create(
            model=PRIMARY_MODEL,
            messages=messages,
            extra_body={"models": FALLBACK_MODELS}
        )
    except Exception:
        # محاولة طوارئ مباشرة عبر الموجه المجاني في حال فشل السلسلة الأولى
        response = client.chat.completions.create(
            model="openrouter/free",
            messages=messages
        )

    reply_text = ""
    if response and response.choices and response.choices[0].message:
        reply_text = clean_reply_text(response.choices[0].message.content)

    if reply_text:
        # حفظ نسخة نصية خفيفة في الذاكرة لتجنب إعادة إرسال بيانات الصور الثقيلة كل مرة
        saved_user_msg = history_text if history_text is not None else user_content
        history.append({"role": "user", "content": saved_user_msg})
        history.append({"role": "assistant", "content": reply_text})
        user_chats[user_id] = history[-MAX_HISTORY_MESSAGES:]

    return reply_text

def send_long_reply(message, reply_text):
    """تقسيم الرسالة تلقائياً إذا تجاوزت حد تليجرام (4096 حرف)"""
    for i in range(0, len(reply_text), 4000):
        bot.reply_to(message, reply_text[i:i+4000])

@bot.message_handler(commands=['start'])
def send_welcome(message):
    bot.reply_to(
        message,
        "مرحباً! أنا نولان، جاهز لمساعدتك. 👋\n"
        "يمكنك إرسال نصوص، صور، أو ملفات (مثل PDF وملفات نصية) للنقاش حولها.\n"
        "(أرسل /reset إذا أردت مسح الذاكرة والبدء بمحادثة جديدة)"
    )

@bot.message_handler(commands=['reset'])
def reset_chat(message):
    user_id = message.from_user.id
    if user_id in user_chats:
        del user_chats[user_id]
    bot.reply_to(message, "تم مسح ذاكرة محادثتنا بنجاح! نبدأ من جديد 🔄")

# --------------------------------------------------------
# أمر المناداة /nolan
# --------------------------------------------------------
@bot.message_handler(commands=['nolan'])
def handle_nolan_command(message):
    try:
        bot.send_chat_action(message.chat.id, 'typing')
        user_id = message.from_user.id

        parts = message.text.split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            prompt = parts[1].strip()
        else:
            prompt = "شخص ما ناداك باسمك فقط الآن، رد عليه برد عشوائي قصير وعفوي حسب شخصيتك واسأله شلون تكدر تساعده."

        reply_text = send_to_openrouter(user_id, prompt)

        if reply_text:
            send_long_reply(message, reply_text)
        else:
            bot.reply_to(message, "ها عيني، موجود! شلون أگدر أساعدك؟ 👋")

    except Exception as e:
        try:
            error_message = f"تعذر الرد حالياً ⚠️\n\nالسبب:\n{str(e)[:1000]}"
            bot.reply_to(message, error_message)
        except Exception as send_err:
            print(f"فشل إرسال رسالة الخطأ: {send_err}")

# --------------------------------------------------------
# 1. معالجة الرسائل النصية
# --------------------------------------------------------
@bot.message_handler(content_types=['text'])
def handle_message(message):
    if not should_reply(message):
        return

    try:
        bot.send_chat_action(message.chat.id, 'typing')
        user_id = message.from_user.id

        reply_text = send_to_openrouter(user_id, message.text)

        if reply_text:
            send_long_reply(message, reply_text)
        else:
            bot.reply_to(message, "لم أتمكن من توليد رد لهذه الرسالة، جرب صياغتها بطريقة أخرى.")

    except Exception as e:
        try:
            error_message = f"تعذر الرد حالياً ⚠️\n\nالسبب:\n{str(e)[:1000]}"
            bot.reply_to(message, error_message)
        except Exception as send_err:
            print(f"فشل إرسال رسالة الخطأ: {send_err}")

# --------------------------------------------------------
# 2. معالجة الصور
# --------------------------------------------------------
@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    if not should_reply(message):
        return

    try:
        bot.send_chat_action(message.chat.id, 'typing')
        user_id = message.from_user.id

        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        b64_image = base64.b64encode(downloaded_file).decode("utf-8")

        prompt = message.caption if message.caption else "شنو موجود بهذه الصورة؟ اشرحلي باختصار."

        user_content = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}
            }
        ]

        reply_text = send_to_openrouter(
            user_id,
            user_content,
            history_text=f"[أرسل المستخدم صورة] {prompt}"
        )

        if reply_text:
            send_long_reply(message, reply_text)
        else:
            bot.reply_to(message, "ما گدرت أقرأ الصورة بشكل واضح، جرب ترسلها مرة ثانية.")

    except Exception as e:
        try:
            error_message = f"تعذر معالجة الصورة حالياً ⚠️\n\nالسبب:\n{str(e)[:1000]}"
            bot.reply_to(message, error_message)
        except Exception as send_err:
            print(f"فشل إرسال رسالة الخطأ: {send_err}")

# --------------------------------------------------------
# 3. معالجة الملفات (PDF, صور كملف, TXT, CSV, أكواد برمجية)
# --------------------------------------------------------
@bot.message_handler(content_types=['document'])
def handle_document(message):
    if not should_reply(message):
        return

    try:
        doc = message.document

        if doc.file_size and doc.file_size > 20 * 1024 * 1024:
            bot.reply_to(message, "حجم الملف أكبر من 20 ميجابايت، تليجرام ما يسمح للبوت بتحميل ملفات بهذا الحجم ⚠️")
            return

        bot.send_chat_action(message.chat.id, 'typing')
        user_id = message.from_user.id

        file_info = bot.get_file(doc.file_id)
        downloaded_file = bot.download_file(file_info.file_path)

        mime_type = (doc.mime_type or "").lower()
        file_name = doc.file_name or "ملف"
        prompt = message.caption if message.caption else f"اقرأ هذا الملف ({file_name}) ولخصلي محتواه باختصار."

        # حالة 1: إذا كان الملف صورة مرسلة كمستند
        if mime_type.startswith("image/"):
            b64_image = base64.b64encode(downloaded_file).decode("utf-8")
            user_content = [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{b64_image}"}
                }
            ]
            reply_text = send_to_openrouter(
                user_id,
                user_content,
                history_text=f"[أرسل المستخدم صورة ({file_name})] {prompt}"
            )

        # حالة 2: ملف PDF
        elif mime_type == "application/pdf" or file_name.lower().endswith(".pdf"):
            reader = PdfReader(io.BytesIO(downloaded_file))
            extracted_pages = [page.extract_text() or "" for page in reader.pages]
            extracted_text = "\n".join(extracted_pages).strip()

            if not extracted_text:
                bot.reply_to(message, "هذا الـ PDF عبارة عن صور ممسوحة ضوئياً (بدون نص قابل للقراءة)، جرب تاخذله لقطات شاشة وترسلها كصور 📸")
                return

            truncated_text = extracted_text[:25000]
            full_prompt = f"{prompt}\n\n--- محتوى الملف ({file_name}) ---\n{truncated_text}"
            reply_text = send_to_openrouter(user_id, full_prompt)

        # حالة 3: الملفات النصية والأكواد (TXT, PY, CSV, JSON, MD...)
        else:
            text_content = downloaded_file.decode("utf-8", errors="replace").strip()
            if not text_content:
                bot.reply_to(message, "ما گدرت أقرأ محتوى هذا الملف، تأكد إنه PDF أو ملف نصي.")
                return

            truncated_text = text_content[:25000]
            full_prompt = f"{prompt}\n\n--- محتوى الملف ({file_name}) ---\n{truncated_text}"
            reply_text = send_to_openrouter(user_id, full_prompt)

        if reply_text:
            send_long_reply(message, reply_text)
        else:
            bot.reply_to(message, "ما گدرت أقرأ محتوى هذا الملف، تأكد إنه بصيغة مدعومة مثل PDF أو ملف نصي.")

    except Exception as e:
        try:
            error_message = f"تعذر قراءة الملف حالياً ⚠️\n(تأكد إن الصيغة مدعومة مثل PDF أو TXT أو صور)\n\nالسبب:\n{str(e)[:1000]}"
            bot.reply_to(message, error_message)
        except Exception as send_err:
            print(f"فشل إرسال رسالة الخطأ: {send_err}")

# تشغيل البوت مع إعادة تشغيل تلقائية في حال انقطاع الاتصال
def run_bot():
    print("جاري تشغيل البوت...")
    while True:
        try:
            bot.remove_webhook()
            time.sleep(1)
            get_bot_id()
            bot.infinity_polling(
                skip_pending=True,
                timeout=20,
                long_polling_timeout=20
            )
        except Exception as e:
            print(f"توقف البوت بسبب خطأ، سيتم إعادة التشغيل بعد 5 ثوانٍ: {e}")
            time.sleep(5)

if __name__ == "__main__":
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    bot_thread.start()

    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, use_reloader=False)