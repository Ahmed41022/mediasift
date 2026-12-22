"""The Arabic of the reasons: why a file is kept, removed or left open, and "Why?".

The glossary and the choices of ``ar.py`` hold here too. More words, used everywhere:

    kept file        الملف المُبقى عليه
    folder of copies مجلد نسخ
    hard link        رابط صلب
    raw file         الملف الخام
    detail           التفاصيل
    bit rate         معدل البت
    codec            الترميز
    cover            الغلاف
    rule             قاعدة (القواعد)
    suggestion       اقتراح

A reason is a list of short parts after "أُبقي عليه:", so each part reads as a phrase of its own
("دقة أعلى"، "في المجلد …"). Names of formats (JPEG, EXIF, HDR) stay Latin, as everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping

from mediasift.gui.i18n.bidi import isolate as key

RULE_TITLES: Mapping[str, str] = {
    # every kind
    "read_only": "المجلدات المخصصة للقراءة فقط",
    "avoid_folder": "المجلدات غير المفضّلة",
    "prefer_folder": "المجلدات المفضّلة",
    "root_rank": "ترتيب مجلدات مكتبتك",
    "hard_link": "الملفات ذات الأسماء المتعددة",
    "name": "اسم الملف",
    "oldest": "التاريخ",
    "shallow_path": "المسار الأقصر",
    # pictures
    "lesser_copy": "الصورة الأفضل بوضوح",
    "resolution": "أبعاد الصورة",
    "jpeg_quality": "جودة JPEG",
    "sharpness": "حدة الصورة",
    "metadata": "بيانات الكاميرا",
    "bytes_per_pixel": "التفاصيل في كل بكسل",
    "exposure": "التعريض الضوئي",
    "format": "صيغة الملف",
    # videos
    "sound_track": "وجود الصوت",
    "video_resolution": "أبعاد الصورة",
    "frame_rate": "سلاسة الحركة",
    "colour": "ألوان HDR وعمق 10 بت",
    "bitrate": "جودة الصورة",
    "video_facts": "بيانات الكاميرا",
    "video_length": "أطول بوضوح",
    "larger_picture": "أي صورة أكبر",
    "more_bits": "أي معدل بت أعلى",
    "duration": "المدة",
    # sounds
    "lossless": "بلا فقد",
    "sound_quality": "جودة الصوت",
    "sound_tags": "الوسوم والغلاف",
}
"""The rules that choose a file to keep, by their stable code (``keeper.ruleset.RULE_TEXTS``)."""

CATALOG: dict[str, str] = {
    "kept: {reasons}": "أُبقي عليه: {reasons}",
    # --- what is decided whatever the rules say ---
    "same sound, different picture: check before removing": (
        "الصوت نفسه والصورة مختلفة: تحقق قبل الإزالة"
    ),
    "the full video: the others are parts of it": "الفيديو الكامل: الملفات الأخرى أجزاء منه",
    "kept: the recording the others were compared with": (
        "أُبقي عليه: التسجيل الذي قورنت به الملفات الأخرى"
    ),
    "kept: nothing sets the files apart, so the first one found": (
        "أُبقي عليه: لا شيء يميّز بين الملفات، فاختير أول ملف عُثر عليه"
    ),
    "lossless, which the kept file is not: check before removing": (
        "بلا فقد، بخلاف الملف المُبقى عليه: تحقق قبل الإزالة"
    ),
    "longer than the kept file: check before removing": (
        "أطول من الملف المُبقى عليه: تحقق قبل الإزالة"
    ),
    "a larger picture without sound: check before removing": (
        "صورته أكبر لكنه بلا صوت: تحقق قبل الإزالة"
    ),
    "in a read-only folder: it cannot be removed": "في مجلد للقراءة فقط: لا يمكن إزالته",
    "another name of {name} (hard link): removing it frees nothing": (
        "اسم آخر للملف {name} (رابط صلب): إزالته لا تحرر أي مساحة"
    ),
    "edited version of {name}": "نسخة معدّلة من {name}",
    "the best developed picture beside {name}": "أفضل صورة معالَجة إلى جانب الملف الخام {name}",
    "the raw file beside {name}": "الملف الخام إلى جانب {name}",
    "burst: {name} looks best, the rest is up to you": (
        "لقطات متتابعة: تبدو {name} الأفضل، والباقي متروك لك"
    ),
    "a part of {name}, {range}": "جزء من {name}، {range}",
    "a part of {name}": "جزء من {name}",
    "duplicate of {name}": "نسخة من {name}",
    "not available ({why})": "غير متاح ({why})",
    "motion part of the Live Photo {name}: it goes with the photo": (
        "الجزء المتحرك من الصورة الحية {name}: يُنقل مع الصورة"
    ),
    # --- the words the library fills in ---
    "date": "التاريخ",
    "camera": "الكاميرا",
    "location": "الموقع",
    "artist": "الفنان",
    "title": "العنوان",
    "album": "الألبوم",
    "track": "رقم المقطوعة",
    "cover": "الغلاف",
    "disabled": "مجلده متوقف",
    "missing": "مفقود",
    "error": "تعذّرت قراءته",
    "placeholder": "محفوظ في السحابة فقط",
    "unknown codec": "ترميز غير معروف",
    # --- the rules of every kind ---
    "in a read-only folder": "في مجلد للقراءة فقط",
    "not in a folder of copies": "ليس في مجلد نسخ",
    "in {folder}, a folder of copies": "في {folder}، وهو مجلد نسخ",
    "in preferred folder {folder}": "في المجلد المفضّل {folder}",
    "in {folder}": "في المجلد {folder}",
    "original camera name": "اسم أصلي من الكاميرا",
    "name of a copy": "اسم يدل على نسخة",
    "name not marked as a copy": "اسم لا يدل على نسخة",
    "taken earlier ({time})": "التُقط قبل غيره ({time})",
    "older file ({time})": "ملف أقدم ({time})",
    "older file": "ملف أقدم",
    "shorter path": "مسار أقصر",
    "has other names (hard links): removing it would free nothing": (
        "له أسماء أخرى (روابط صلبة): إزالته لن تحرر أي مساحة"
    ),
    # --- the rules of pictures ---
    "higher resolution ({size})": "دقة أعلى ({size})",
    "more real detail at the same size": "تفاصيل حقيقية أكثر بالأبعاد نفسها",
    "less compressed (JPEG quality about {quality})": "أقل ضغطًا (جودة JPEG نحو {quality})",
    "more detail stored per pixel": "تفاصيل محفوظة أكثر في كل بكسل",
    "sharper": "صورة أكثر حدة",
    "better exposed (less clipped)": "تعريض ضوئي أفضل (تفاصيل أقل ضاعت في السطوع أو العتمة)",
    "more complete metadata ({facts})": "بيانات أكمل عن التصوير ({facts})",
    "has EXIF": "فيه بيانات EXIF",
    "{format} is more likely the original format": "{format} هي على الأرجح الصيغة الأصلية",
    # --- the rules of videos ---
    "has sound": "فيه صوت",
    "real detail at {size}: the larger copy shows no more": (
        "تفاصيل حقيقية بأبعاد {size}: النسخة الأكبر لا تُظهر أكثر منها"
    ),
    "smoother motion ({count} frames a second)": "حركة أسلس (عدد الصور في الثانية: {count})",
    "HDR colour": "ألوان HDR",
    "10-bit colour": "ألوان بعمق 10 بت",
    "better picture quality ({codec}, {detail})": "جودة صورة أفضل ({codec}، {detail})",
    "higher bit rate ({detail})": "معدل بت أعلى ({detail})",
    "longer ({seconds} s)": "أطول ({seconds} ثانية)",
    # --- the rules of sounds ---
    "lossless ({codec})": "بلا فقد ({codec})",
    "lossless ({codec}), though its sound ends at {frequency}": (
        "بلا فقد ({codec})، مع أن صوته ينتهي عند {frequency}"
    ),
    "has sound above {frequency} that another file lacks": (
        "فيه ترددات أعلى من {frequency} ليست في ملف آخر"
    ),
    "stereo, unlike another file": "صوت مجسّم، بخلاف ملف آخر",
    "better sound quality ({codec}, {detail})": "جودة صوت أفضل ({codec}، {detail})",
    "better sound quality on paper ({codec}, {detail})": (
        "جودة صوت أفضل بحسب الأرقام وحدها ({codec}، {detail})"
    ),
    "more detail ({detail})": "تفاصيل أكثر ({detail})",
    "more complete tags ({facts})": "وسوم أكمل ({facts})",
    "has tags, though their text is damaged": "فيه وسوم، لكن نصها تالف",
    "name of a voice note, converted": "اسم رسالة صوتية جرى تحويلها",
    "name or format of a voice recorder": "اسم أو صيغة من مسجّل صوت",
    "name of a recorder": "اسم من برنامج تسجيل",
    # --- "Why?" ---
    "Why?": "لماذا؟",
    "Why each file is kept, removed or left open (W)": (
        "سبب إبقاء كل ملف أو إزالته أو تركه دون حسم (" + key("W") + ")"
    ),
    "W why": key("W") + " لماذا؟",
    "Why these decisions?": "لماذا هذه القرارات؟",
    "Back to the files (Esc or W)": "العودة إلى الملفات (" + key("Esc") + " أو " + key("W") + ")",
    "Reading the reasons": "جارٍ قراءة الأسباب",
    "The reasons cannot be read: {error}": "تعذّرت قراءة الأسباب: {error}",
    "Nothing in a burst is ever suggested for removal. The rules only say which shot looks "
    "best; the rest is up to you.": (
        "لا يُقترح أبدًا إزالة شيء من اللقطات المتتابعة. تبيّن القواعد فقط أي لقطة تبدو الأفضل، "
        "والباقي متروك لك."
    ),
    "The full video is kept, and no clip is ever suggested for removal: it may be the only cut "
    "somebody wants. You decide about the clips.": (
        "يُبقى على الفيديو الكامل، ولا تُقترح أبدًا إزالة مقطع مقتطع منه، فقد يكون هو المقطع "
        "المطلوب الوحيد. القرار بشأن المقاطع لك."
    ),
    "Nothing is suggested here: only the tags of these files are alike, and their sound was not "
    "found to be the same. Listen, then decide.": (
        "لا يُقترح شيء هنا: تتشابه هذه الملفات في وسومها فقط، ولم يتبيّن أن صوتها واحد. استمع ثم قرر."
    ),
    'Nothing was suggested for this group yet. Press "{button}".': (
        "لم يُقترح شيء لهذه المجموعة بعد. اضغط «{button}»."
    ),
    "A new suggestion would differ: the rules, the files or your decisions changed since this "
    'one was made. Press "{button}" to make a new one.': (
        "سيختلف الاقتراح لو قُدّم الآن: تغيّرت القواعد أو الملفات أو قراراتك بعد تقديمه. اضغط "
        "«{button}» للحصول على اقتراح جديد."
    ),
    "Out of date: a new suggestion would differ for this file.": (
        "لم يعد محدَّثًا: سيختلف الاقتراح الجديد لهذا الملف."
    ),
    "Compared with {name}, the best of the others:": "مقارنةً بأفضل الملفات الأخرى، {name}:",
    "Compared with the kept file, {name}:": "مقارنةً بالملف المُبقى عليه، {name}:",
    "Compared with {name}, the one to keep by the rules:": (
        "مقارنةً بالملف {name}، الذي تختاره القواعد للإبقاء:"
    ),
    "No rule tells the two apart.": "لا تميّز أي قاعدة بين الملفين.",
    "this file": "هذا الملف",
    "the kept file": "الملف المُبقى عليه",
    "the other file": "الملف الآخر",
    "This decided, for {file}:": "ما حسم الأمر لصالح {file}:",
    "Also for {file}:": "لصالح {file} أيضًا:",
    "For {file}:": "لصالح {file}:",
    "The rules weigh the same for both files.": "كفّتا القواعد متساويتان للملفين.",
    "By the rules alone, {file} would come first.": "وفق القواعد وحدها، يتقدّم {file}.",
}
