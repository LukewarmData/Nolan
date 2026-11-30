import telebot
from openai import OpenAI
from google import genai
from google.genai import types
from pypdf import PdfReader
from ddgs import DDGS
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
    return "نولان يعمل بالنظام الهجين (OpenRouter + Gemini) مع البحث التلقائي 24/7!"

# 2. جلب المفاتيح من بيئة الاستضافة
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

# 3. تهيئة الاتصالات (OpenRouter + Gemini + Telegram)
openrouter_client = None
if OPENROUTER_API_KEY:
    openrouter_client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_API_KEY,
        timeout=60.0,
        default_headers={
            "HTTP-Referer": "https://render.com",
            "X-Title": "Nolan Telegram Bot"
        }
    )

gemini_client = None
if GEMINI_API_KEY:
    gemini_client = genai.Client(api_key=GEMINI_API_KEY)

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
# إعدادات النماذج (OpenRouter أولاً -> ثم Gemini تلقائياً)
# --------------------------------------------------------
OPENROUTER_PRIMARY_MODEL = "nvidia/nemotron-3.5-super-vl:free"
OPENROUTER_FALLBACK_MODELS = [
    "google/gemma-4-31b-it:free",
    "openrouter/free"
]

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash"
]

# شخصية البوت
MY_SYSTEM_PROMPT = """
أنت بوت ذكاء اصطناعي واسمك "نولان". 
تمت برمجتك بواسطة المبرمج ( حسين عدنان عبد الأمام ).
إذا سألك من صنعك، أخبره باسم مبرمجك . 
وأجب باللهجة العراقية, واستخدم الايموجيات في الردود عند الحاجة, ولا تجب بالتفصيل الا عندما يطلب منك ذالك
"""

# ذاكرة موحدة لكل مستخدم (تعمل مع OpenRouter و Gemini معاً)
user_chats = {}
MAX_HISTORY_MESSAGES = 20

# نمط اكتشاف طلب البحث التلقائي من أي موديل
SEARCH_TAG_PATTERN = re.compile(r"\[SEARCH:\s*(.+?)\]", flags=re.IGNORECASE)

def get_baghdad_time():
    """جلب التاريخ والوقت الحالي بدقة بتوقيت بغداد (UTC+3)"""
    baghdad_tz = timezone(timedelta(hours=3))
    now = datetime.now(baghdad_tz)
    return now.strftime("%Y-%m-%d | %I:%M %p")

def build_system_prompt(allow_search=True):
    """دمج شخصية البوت مع التاريخ الحي وصلاحية البحث التلقائي"""
    base = (
        f"{MY_SYSTEM_PROMPT}\n\n"
        f"معلومة زمنية دقيقة ومحدثة: التاريخ والوقت الحالي الآن في بغداد (العراق) هو: {get_baghdad_time()}.\n"
        f"اعتمد دائماً على هذا التاريخ كالوقت الحقيقي الحالي."
    )
    if allow_search:
        base += (
            "\n\nلديك صلاحية البحث المباشر في الإنترنت مجاناً.\n"
            "إذا احتاج سؤال المستخدم إلى معلومات حديثة أو حية (مثل أخبار اليوم، أسعار الصرف أو المنتجات، "
            "الطقس، نتائج المباريات، إصدارات حديثة، أو أي معلومة غير متأكد منها)، لا تخمّن أبداً! "
            "فقط أجب بهذا السطر وحده بدون أي كلام إضافي:\n"
            "[SEARCH: عبارة البحث المناسبة]\n"
            "وسيقوم النظام بجلب النتائج الحية لك فوراً. أما الدردشة العادية أو البرمجة أو المعلومات الثابتة فأجب عليها مباشرة بدون استخدام الوسم."
        )
    else:
        base += (
            "\n\nأجب المستخدم مباشرة بأسلوبك المعتاد بناءً على المعلومات ونتائج البحث المتوفرة لديك، "
            "ولا تكتب وسم [SEARCH: ...] نهائياً في ردك."
        )
    return base

def clean_reply_text(text):
    """تنظيف الرد من أي وسوم تفكير داخلية مثل <think>...</think> إن وُجدت"""
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    return cleaned.strip()

def search_web(query, max_results=5):
    """البحث المجاني في الإنترنت عبر مكتبة ddgs (نصوص ثم أخبار كبديل)"""
    results = []
    try:
        with DDGS(timeout=10) as ddgs:
            results = list(ddgs.text(query, max_results=max_results) or [])
            if not results:
                results = list(ddgs.news(query, max_results=max_results) or [])
    except Exception as e:
        print(f"فشل البحث في الإنترنت عن ({query}): {e}")
        return ""

    if not results:
        return ""

    formatted = []
    for idx, item in enumerate(results, 1):
        title = (item.get("title") or "").strip()
        body = (item.get("body") or "").strip()
        link = (item.get("href") or item.get("url") or "").strip()
        formatted.append(f"{idx}. {title}\n{body}\nالمصدر: {link}")

    return "\n\n".join(formatted)

def append_text_to_openrouter_content(content, extra_text):
    """إرفاق نتائج البحث سواء كان الطلب نصاً فقط أو نصاً مع صورة"""
    if isinstance(content, list):
        return content + [{"type": "text", "text": extra_text}]
    return f"{content}\n\n{extra_text}"

def ask_openrouter(history, openrouter_content, allow_search=True):
    """محاولة الرد عبر OpenRouter"""
    if not openrouter_client:
        raise RuntimeError("مفتاح OPENROUTER_API_KEY غير مضاف.")

    messages = [{"role": "system", "content": build_system_prompt(allow_search=allow_search)}]
    messages.extend(history[-MAX_HISTORY_MESSAGES:])
    messages.append({"role": "user", "content": openrouter_content})

    response = openrouter_client.chat.completions.create(
        model=OPENROUTER_PRIMARY_MODEL,
        messages=messages,
        extra_body={"models": OPENROUTER_FALLBACK_MODELS}
    )

    if response and response.choices and response.choices[0].message:
        return clean_reply_text(response.choices[0].message.content)
    return ""

def ask_gemini(history, prompt_text, raw_bytes=None, mime_type=None, allow_search=True):
    """محاولة الرد عبر Google Gemini كبديل تلقائي مع الحفاظ على الذاكرة"""
    if not gemini_client:
        raise RuntimeError("مفتاح GEMINI_API_KEY غير مضاف.")

    gemini_contents = []
    for msg in history[-MAX_HISTORY_MESSAGES:]:
        role = "model" if msg["role"] == "assistant" else "user"
        gemini_contents.append(
            types.Content(
                role=role,
                parts=[types.Part.from_text(text=msg["content"])]
            )
        )

    current_parts = []
    if raw_bytes and mime_type:
        current_parts.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))
    current_parts.append(types.Part.from_text(text=prompt_text))

    gemini_contents.append(types.Content(role="user", parts=current_parts))

    last_err = None
    for model_name in GEMINI_MODELS:
        try:
            response = gemini_client.models.generate_content(
                model=model_name,
                contents=gemini_contents,
                config=types.GenerateContentConfig(
                    system_instruction=build_system_prompt(allow_search=allow_search)
                )
            )
            if response and response.text:
                return clean_reply_text(response.text)
        except Exception as e:
            last_err = e
            print(f"فشل نموذج Gemini ({model_name}): {e}")
            continue

    raise last_err if last_err else RuntimeError("تعذر الحصول على رد من Gemini.")

def call_hybrid_models(history, openrouter_content, gemini_prompt, raw_bytes=None, mime_type=None, prefer_gemini=False, allow_search=True):
    """استدعاء OpenRouter أولاً ثم التحويل التلقائي لـ Gemini عند الحاجة"""
    reply_text = ""
    openrouter_error = None

    if not prefer_gemini and openrouter_client:
        try:
            reply_text = ask_openrouter(history, openrouter_content, allow_search=allow_search)
        except Exception as e:
            openrouter_error = e
            print(f"تعذر OpenRouter، جاري التحويل التلقائي إلى Gemini: {e}")

    if not reply_text:
        if gemini_client:
            try:
                reply_text = ask_gemini(
                    history,
                    gemini_prompt,
                    raw_bytes=raw_bytes,
                    mime_type=mime_type,
                    allow_search=allow_search
                )
            except Exception as gemini_error:
                if openrouter_error:
                    raise RuntimeError(
                        f"انتهت حدود OpenRouter وفشل Gemini أيضاً:\n"
                        f"- OpenRouter: {openrouter_error}\n"
                        f"- Gemini: {gemini_error}"
                    )
                raise gemini_error
        else:
            if openrouter_error:
                raise openrouter_error
            raise RuntimeError("لم يتم إعداد أي مفتاح API (OpenRouter أو Gemini).")

    return reply_text

def send_hybrid(user_id, openrouter_content, gemini_prompt, history_text=None, raw_bytes=None, mime_type=None, prefer_gemini=False, allow_search=True, chat_id=None):
    """
    النظام الهجين مع البحث التلقائي:
    1. يرسل الطلب للنموذج (OpenRouter ثم Gemini).
    2. إذا طلب النموذج البحث عبر [SEARCH: ...]، يبحث تلقائياً عبر ddgs ويعيد النتائج للنموذج لتوليد الرد النهائي.
    3. يحفظ السؤال والرد النهائي فقط في الذاكرة الموحدة.
    """
    history = user_chats.setdefault(user_id, [])

    reply_text = call_hybrid_models(
        history,
        openrouter_content=openrouter_content,
        gemini_prompt=gemini_prompt,
        raw_bytes=raw_bytes,
        mime_type=mime_type,
        prefer_gemini=prefer_gemini,
        allow_search=allow_search
    )

    # التحقق مما إذا قرر النموذج البحث في الإنترنت
    if allow_search and reply_text:
        match = SEARCH_TAG_PATTERN.search(reply_text)
        if match:
            search_query = match.group(1).strip().strip('"\'«»')
            print(f"بحث تلقائي بواسطة نولان: {search_query}")

            if chat_id:
                try:
                    bot.send_chat_action(chat_id, 'typing')
                except Exception:
                    pass

            web_results = search_web(search_query)

            if web_results:
                search_block = (
                    f"--- نتائج البحث المباشر من الإنترنت عن ({search_query}) ---\n"
                    f"{web_results}\n"
                    f"---\n"
                    f"اعتمد على هذه النتائج الحية للإجابة على سؤال المستخدم بدقة وبأسلوبك المعتاد."
                )
            else:
                search_block = (
                    f"--- ملاحظة من النظام ---\n"
                    f"تعذر جلب نتائج حية من الإنترنت حالياً عن ({search_query}). "
                    f"أجب بما تعرفه بصدق، ووضّح للمستخدم باختصار أن البحث لم يُرجع نتائج حالياً."
                )

            enriched_openrouter = append_text_to_openrouter_content(openrouter_content, search_block)
            enriched_gemini = f"{gemini_prompt}\n\n{search_block}"

            reply_text = call_hybrid_models(
                history,
                openrouter_content=enriched_openrouter,
                gemini_prompt=enriched_gemini,
                raw_bytes=raw_bytes,
                mime_type=mime_type,
                prefer_gemini=prefer_gemini,
                allow_search=False
            )
            # تنظيف احتياطي في حال أعاد النموذج كتابة الوسم
            reply_text = SEARCH_TAG_PATTERN.sub("", reply_text).strip()

    # حفظ الرسالة والرد النهائي في الذاكرة الموحدة
    if reply_text:
        saved_user_msg = history_text if history_text is not None else gemini_prompt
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
        "يمكنك إرسال نصوص، صور، أو ملفات (مثل PDF وملفات نصية)، وأگدر أبحثلك بالإنترنت تلقائياً عند الحاجة! 🌐\n"
        "(أرسل /search متبوعاً بسؤالك للبحث الفوري، أو /reset لمسح الذاكرة)"
    )

@bot.message_handler(commands=['reset'])
def reset_chat(message):
    user_id = message.from_user.id
    if user_id in user_chats:
        del user_chats[user_id]
    bot.reply_to(message, "تم مسح ذاكرة محادثتنا بنجاح! نبدأ من جديد 🔄")

# --------------------------------------------------------
# أمر البحث الفوري المباشر /search (يوفر استهلاك الطلبات)
# --------------------------------------------------------
@bot.message_handler(commands=['search'])
def handle_search_command(message):
    try:
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            bot.reply_to(message, "اكتب الشي اللي تريد أبحثلك عنه بعد الأمر، مثال:\n`/search سعر الدولار اليوم في العراق`", parse_mode="Markdown")
            return

        bot.send_chat_action(message.chat.id, 'typing')
        user_id = message.from_user.id
        query = parts[1].strip()

        web_results = search_web(query)
        if web_results:
            full_prompt = (
                f"سؤال المستخدم: {query}\n\n"
                f"--- نتائج البحث المباشر من الإنترنت ---\n"
                f"{web_results}\n"
                f"---\n"
                f"اعتمد على هذه النتائج الحية للإجابة بدقة وباختصار."
            )
        else:
            full_prompt = f"سؤال المستخدم: {query}\n(ملاحظة: تعذر جلب نتائج من الإنترنت حالياً، أجب بما تعرفه بصدق)."

        reply_text = send_hybrid(
            user_id,
            openrouter_content=full_prompt,
            gemini_prompt=full_prompt,
            history_text=query,
            allow_search=False,
            chat_id=message.chat.id
        )

        if reply_text:
            send_long_reply(message, reply_text)
        else:
            bot.reply_to(message, "ما گدرت أجيب إجابة واضحة حالياً، جرب مرة ثانية.")

    except Exception as e:
        try:
            error_message = f"تعذر البحث حالياً ⚠️\n\nالسبب:\n{str(e)[:1000]}"
            bot.reply_to(message, error_message)
        except Exception as send_err:
            print(f"فشل إرسال رسالة الخطأ: {send_err}")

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
            allow_search = True
        else:
            prompt = "شخص ما ناداك باسمك فقط الآن، رد عليه برد عشوائي قصير وعفوي حسب شخصيتك واسأله شلون تكدر تساعده."
            allow_search = False

        reply_text = send_hybrid(
            user_id,
            prompt,
            prompt,
            allow_search=allow_search,
            chat_id=message.chat.id
        )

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

        reply_text = send_hybrid(
            user_id,
            message.text,
            message.text,
            chat_id=message.chat.id
        )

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

        openrouter_content = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}
            }
        ]

        reply_text = send_hybrid(
            user_id,
            openrouter_content=openrouter_content,
            gemini_prompt=prompt,
            history_text=f"[أرسل المستخدم صورة] {prompt}",
            raw_bytes=downloaded_file,
            mime_type="image/jpeg",
            chat_id=message.chat.id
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

        # حالة 1: صورة مرسلة كملف
        if mime_type.startswith("image/"):
            b64_image = base64.b64encode(downloaded_file).decode("utf-8")
            openrouter_content = [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{b64_image}"}
                }
            ]
            reply_text = send_hybrid(
                user_id,
                openrouter_content=openrouter_content,
                gemini_prompt=prompt,
                history_text=f"[أرسل المستخدم صورة ({file_name})] {prompt}",
                raw_bytes=downloaded_file,
                mime_type=mime_type,
                chat_id=message.chat.id
            )

        # حالة 2: ملف PDF
        elif mime_type == "application/pdf" or file_name.lower().endswith(".pdf"):
            reader = PdfReader(io.BytesIO(downloaded_file))
            extracted_pages = [page.extract_text() or "" for page in reader.pages]
            extracted_text = "\n".join(extracted_pages).strip()

            if extracted_text:
                truncated_text = extracted_text[:25000]
                full_prompt = f"{prompt}\n\n--- محتوى الملف ({file_name}) ---\n{truncated_text}"
                reply_text = send_hybrid(
                    user_id,
                    openrouter_content=full_prompt,
                    gemini_prompt=prompt,
                    history_text=f"[أرسل المستخدم ملف PDF ({file_name})] {prompt}",
                    raw_bytes=downloaded_file,
                    mime_type="application/pdf",
                    allow_search=False,
                    chat_id=message.chat.id
                )
            elif gemini_client:
                reply_text = send_hybrid(
                    user_id,
                    openrouter_content=prompt,
                    gemini_prompt=prompt,
                    history_text=f"[أرسل المستخدم ملف PDF ممسوح ضوئياً ({file_name})] {prompt}",
                    raw_bytes=downloaded_file,
                    mime_type="application/pdf",
                    prefer_gemini=True,
                    allow_search=False,
                    chat_id=message.chat.id
                )
            else:
                bot.reply_to(message, "هذا الـ PDF عبارة عن صور ممسوحة ضوئياً، جرب تاخذله لقطات شاشة وترسلها كصور 📸")
                return

        # حالة 3: الملفات النصية والأكواد
        else:
            text_content = downloaded_file.decode("utf-8", errors="replace").strip()
            if not text_content:
                bot.reply_to(message, "ما گدرت أقرأ محتوى هذا الملف، تأكد إنه PDF أو ملف نصي.")
                return

            truncated_text = text_content[:25000]
            full_prompt = f"{prompt}\n\n--- محتوى الملف ({file_name}) ---\n{truncated_text}"
            reply_text = send_hybrid(
                user_id,
                openrouter_content=full_prompt,
                gemini_prompt=full_prompt,
                history_text=f"[أرسل المستخدم ملف ({file_name})] {prompt}",
                allow_search=False,
                chat_id=message.chat.id
            )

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