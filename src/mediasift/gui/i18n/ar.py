"""The Arabic catalogue: every English text of the window and its Modern Standard Arabic.

Glossary: one word for each idea, used everywhere.

    group            مجموعة (مجموعات)
    keep             إبقاء (أبقِ، يُبقى عليه)
    remove           إزالة (أزِل، مُعلَّم للإزالة)
    undecided        غير محسوم
    decision         قرار (قرارات)
    suggest          اقتراح
    apply decisions  تنفيذ القرارات
    quarantine       العزل (مجلد العزل)
    Recycle Bin      سلة المحذوفات
    Trash            سلة المهملات
    undo             تراجع (التراجع عن)
    redo             إعادة
    bring back       إرجاع
    session          جلسة
    library          المكتبة
    scan             فحص
    exact duplicates النسخ المطابقة
    similar pictures الصور المتشابهة
    bursts           اللقطات المتتابعة
    video            فيديو (فيديوهات)
    similar videos   الفيديوهات المتشابهة
    clip             مقطع مقتطع (المقاطع المقتطعة)
    play / pause     تشغيل / إيقاف مؤقت
    similar sounds   الأصوات المتشابهة
    voice note       رسالة صوتية (الرسائل الصوتية)
    recording        تسجيل
    tags             الوسوم (وسوم الملف)
    lossless         بلا فقد
    history          السجل
    overview         نظرة عامة
    job              مهمة
    phone page       صفحة الهاتف
    pairing code     رمز الاقتران

Choices that hold for the whole catalogue:

- Counts are written as "label: {count}" or "{count} من الملفات" rather than "{count} ملفات",
  because Arabic changes the noun with the number (1, 2, 3 to 10, 11 and more) and one
  sentence cannot be right for every count.
- Digits stay Western (0-9): sizes and counts are read next to paths and file names.
- Key names stay Latin, as printed on the keys (K, R, U, Shift+K, Ctrl+Z), and are isolated
  with ``key`` so the bidi algorithm cannot move them. Arrow keys are written as arrows and the
  space bar as المسافة, since neither carries a Latin name on the keyboard.
- Placeholders such as ``{path}`` are isolated by ``tr`` itself in a right-to-left language.
"""

from __future__ import annotations

from mediasift.gui.i18n.bidi import isolate, isolate_left_to_right


def key(name: str) -> str:
    """A key name kept whole inside an Arabic sentence."""
    return isolate(name)


_BRING_BACK_TAIL = (
    " تعود الملفات إلى المجلدات التي أُزيلت منها، والملف الذي صار مكانه مشغولًا يعود بجانبه "
    "باسم جديد؛ ولا يُكتب فوق أي ملف."
)

CATALOG: dict[str, str] = {
    # --- the window, the overview and the jobs ---
    "MediaSift — {folder}": "MediaSift — {folder}",
    "Overview": "نظرة عامة",
    "History": "السجل",
    "Language": "اللغة",
    "Close": "إغلاق",
    "Copy": "نسخ",
    "Cancel": "إلغاء",
    "Ready": "جاهز",
    "Working": "جارٍ العمل",
    "Finished.": "انتهى.",
    "Stopping…": "جارٍ الإيقاف…",
    "Stopped.": "تم الإيقاف.",
    "{done} of {total}": "{done} من {total}",
    "{done} done": "المنجز: {done}",
    # The mark at the start makes the line run right to left: nothing else in it does.
    "{subject}: {detail}": "\u200f{subject}: {detail}",
    "Switching the language": "تبديل اللغة",
    "The library cannot be opened: {reason}": "تعذّر فتح المكتبة: {reason}",
    "Unexpected error: {error}": "خطأ غير متوقع: {error}",
    "Exact duplicates": "النسخ المطابقة",
    "Similar pictures": "الصور المتشابهة",
    "Bursts": "اللقطات المتتابعة",
    "Library": "المكتبة",
    "Groups found": "المجموعات التي عُثر عليها",
    "Loading…": "جارٍ التحميل…",
    "Reading the library": "جارٍ قراءة المكتبة",
    "Upgrading the library to this version. This happens once and may take a minute.": (
        "جارٍ ترقية المكتبة إلى هذا الإصدار. يحدث هذا مرة واحدة وقد يستغرق دقيقة."
    ),
    "Library folder: {path}": "مجلد المكتبة: {path}",
    "{count} {count:file|files}, {size}": "عدد الملفات: {count}، الحجم: {size}",
    "Last scan: {time}": "آخر فحص: {time}",
    "Folders:": "المجلدات:",
    "No folders yet. Add one to start.": "لا توجد مجلدات بعد. أضف مجلدًا للبدء.",
    "not searched yet": "لم يُبحث بعد",
    "{groups} {groups:group|groups}, {size} to free": (
        "عدد المجموعات: {groups}، المساحة الممكن تحريرها: {size}"
    ),
    "Add a folder": "إضافة مجلد",
    "Add a folder…": "إضافة مجلد…",
    "Scan": "فحص",
    "Find duplicates": "البحث عن النسخ المطابقة",
    "Find similar pictures": "البحث عن الصور المتشابهة",
    "Find bursts": "البحث عن اللقطات المتتابعة",
    "Suggest what to keep": "اقتراح ما يُبقى عليه",
    "Adding {folder}": "جارٍ إضافة {folder}",
    "Scanning": "جارٍ الفحص",
    "Finding duplicates": "جارٍ البحث عن النسخ المطابقة",
    "Finding similar pictures": "جارٍ البحث عن الصور المتشابهة",
    "Finding bursts": "جارٍ البحث عن اللقطات المتتابعة",
    "Suggesting what to keep": "جارٍ اقتراح ما يُبقى عليه",
    # --- stages of a job, as the job panel names them ---
    "Looking through the folders": "استعراض المجلدات",
    "Reading the start of each file": "قراءة بداية كل ملف",
    "Reading whole files": "قراءة الملفات كاملة",
    "Checking that the files did not change": "التحقق من أن الملفات لم تتغير",
    "Making groups": "تكوين المجموعات",
    "Reading picture features": "قراءة خصائص الصور",
    "Loading picture features": "تحميل خصائص الصور",
    "Comparing pictures": "مقارنة الصور",
    "Measuring picture quality": "قياس جودة الصور",
    "Looking for enlarged videos": "البحث عن الفيديوهات المكبَّرة",
    "Measuring sound quality": "قياس جودة الصوت",
    "Choosing the files to keep": "اختيار الملفات التي يُبقى عليها",
    "Moving the files": "نقل الملفات",
    "Bringing the files back": "إرجاع الملفات",
    # --- the group list ---
    "Counting groups": "جارٍ عدّ المجموعات",
    "Reading groups": "جارٍ قراءة المجموعات",
    "The groups could not be read: {error}": "تعذّرت قراءة المجموعات: {error}",
    "{count} {count:group|groups}, {size} to free": (
        "عدد المجموعات: {count}، المساحة الممكن تحريرها: {size}"
    ),
    "{count} {count:file|files}, {size} to free": (
        "عدد الملفات: {count}، المساحة الممكن تحريرها: {size}"
    ),
    "{kept} kept, {removed} to remove": "للإبقاء: {kept}، للإزالة: {removed}",
    "{kept} chosen, {other} not chosen": "المختارة: {kept}، غير المختارة: {other}",
    "Nothing decided yet": "لم يُحسم شيء بعد",
    "No moment chosen yet": "لم تُختر لقطة بعد",
    "and {count} more": "وغيرها: {count}",
    'Not searched yet. Press "{button}" on the Overview page.': (
        "لم يُبحث بعد. اضغط «{button}» في صفحة «نظرة عامة»."
    ),
    "No exact duplicates were found.": "لم يُعثر على نسخ مطابقة.",
    "No similar pictures were found.": "لم يُعثر على صور متشابهة.",
    "No bursts were found.": "لم يُعثر على لقطات متتابعة.",
    "Nothing left here: the files of the groups that were found were moved or changed, or "
    'are gone. After adding new files or changing others, scan and press "{button}" again: '
    "there may be more.": (
        "لم يبقَ شيء هنا: ملفات المجموعات التي عُثر عليها نُقلت أو تغيّرت أو لم تعد موجودة. بعد إضافة "
        "ملفات جديدة أو تغيير غيرها، افحص ثم اضغط «{button}» مرة أخرى: قد يكون هناك المزيد."
    ),
    "nothing left; a new search may find more": "لم يبقَ شيء؛ قد يجد بحث جديد المزيد",
    "That group is not shown any more, as its files were moved or changed, or are gone. "
    "Nothing was changed.": (
        "لم تعد تلك المجموعة معروضة، لأن ملفاتها نُقلت أو تغيّرت أو لم تعد موجودة. لم يتغير شيء."
    ),
    # --- the compare view ---
    "Choose a group to compare its files.": "اختر مجموعة لمقارنة ملفاتها.",
    "{count} {count:file|files}, {size} each": "عدد الملفات: {count}، حجم كل منها: {size}",
    "{count} {count:file|files}, {size} in all": "عدد الملفات: {count}، الحجم الكلي: {size}",
    "this kind of file cannot be read": "لا يمكن قراءة هذا النوع من الملفات",
    "an optional library that reads this kind of file is not installed": (
        "المكتبة الاختيارية التي تقرأ هذا النوع من الملفات غير مثبتة"
    ),
    "the file is damaged": "الملف تالف",
    "the file is incomplete": "الملف غير مكتمل",
    "the file is empty": "الملف فارغ",
    "the file could not be read from the disk": "تعذرت قراءة الملف من القرص",
    "the picture is too large to open": "الصورة أكبر من أن تُفتح",
    "reading the file took too long": "استغرقت قراءة الملف وقتًا أطول من اللازم",
    "This picture cannot be shown: {reason}": "لا يمكن عرض هذه الصورة: {reason}",
    "Read the details of the files": "قراءة تفاصيل الملفات",
    "The details cannot be read: {reason}": "تعذّرت قراءة التفاصيل: {reason}",
    "−": "−",
    "+": "+",
    "100%": "100%",
    "Zoom out (-)": "تصغير (" + key("-") + ")",
    "Zoom in (+)": "تكبير (" + key("+") + ")",
    "Fit": "ملاءمة",
    "Show the whole pictures": "عرض الصور كاملة",
    "One pixel of the file per screen pixel": "بكسل واحد من الملف لكل بكسل على الشاشة",
    "✓ Keep (suggested)": "✓ إبقاء (مقترح)",
    "✓ Keep (your choice)": "✓ إبقاء (اختيارك)",
    "✗ Remove (suggested)": "✗ إزالة (مقترحة)",
    "✗ Remove (your choice)": "✗ إزالة (اختيارك)",
    "? Undecided": "؟ غير محسوم",
    "Sound files have no picture; compare the details below.": (
        "الملفات الصوتية ليس لها صورة؛ قارن التفاصيل في الأسفل."
    ),
    "This file cannot be shown here.": "لا يمكن عرض هذا الملف هنا.",
    "Name": "الاسم",
    "Folder": "المجلد",
    "Size": "الحجم",
    "Modified": "آخر تعديل",
    "Dimensions": "الأبعاد",
    "Taken": "تاريخ الالتقاط",
    "Camera": "الكاميرا",
    "GPS": "الموقع الجغرافي",
    "Codec": "الترميز",
    "Type": "النوع",
    "Picture": "صورة",
    "Video": "فيديو",
    "Sound": "صوت",
    "{count} {count:byte|bytes}": "{count} بايت",
    # Width before height, read left to right as on every screen and camera.
    "{width} × {height}": isolate_left_to_right("{width} × {height}"),
    "Differs from the other files.": "يختلف عن الملفات الأخرى.",
    # --- reviewing by keyboard ---
    "Keys: Left/Right other file · K keep this, remove the others · Shift+K keep this only · "
    "R remove · U undecided · Down/J/Space next group · Up/F previous group · Ctrl+Z undo · "
    "Ctrl+Y redo": (
        "المفاتيح: "
        + key("←/→")
        + " ملف آخر · "
        + key("K")
        + " إبقاء هذا وإزالة الباقي · "
        + key("Shift+K")
        + " إبقاء هذا فقط · "
        + key("R")
        + " إزالة · "
        + key("U")
        + " غير محسوم · "
        + key("↓")
        + " أو "
        + key("J")
        + " أو المسافة: المجموعة التالية · "
        + key("↑")
        + " أو "
        + key("F")
        + ": المجموعة السابقة · "
        + key("Ctrl+Z")
        + " تراجع · "
        + key("Ctrl+Y")
        + " إعادة"
    ),
    "Down, J or Space: next group. Up or F: previous group.": (
        key("↓")
        + " أو "
        + key("J")
        + " أو المسافة: المجموعة التالية. "
        + key("↑")
        + " أو "
        + key("F")
        + ": المجموعة السابقة."
    ),
    "Left and Right: other file. K, R, U: decide about it.": (
        key("←")
        + " و"
        + key("→")
        + ": ملف آخر. "
        + key("K")
        + " و"
        + key("R")
        + " و"
        + key("U")
        + ": القرار بشأنه."
    ),
    "Keep": "إبقاء",
    "Keep this file, remove the others (K)": "إبقاء هذا الملف وإزالة الباقي (" + key("K") + ")",
    "Keep, leave others": "إبقاء وترك الباقي",
    "Keep this file, leave the others as they are (Shift+K)": (
        "إبقاء هذا الملف وترك الباقي كما هو (" + key("Shift+K") + ")"
    ),
    "Remove": "إزالة",
    "Mark this file remove (R)": "تعليم هذا الملف للإزالة (" + key("R") + ")",
    "Undecided": "غير محسوم",
    "Back to undecided (U)": "العودة إلى غير محسوم (" + key("U") + ")",
    "Undo": "تراجع",
    "Take back the last decision (Ctrl+Z)": "التراجع عن آخر قرار (" + key("Ctrl+Z") + ")",
    "Redo": "إعادة",
    "Do it again (Ctrl+Y or Ctrl+Shift+Z)": (
        "إعادة تنفيذه (" + key("Ctrl+Y") + " أو " + key("Ctrl+Shift+Z") + ")"
    ),
    "Suggest": "اقتراح",
    "Suggest which file to keep in every group. Your own decisions are not changed.": (
        "اقتراح الملف الذي يُبقى عليه في كل مجموعة. لا تتغير قراراتك أنت."
    ),
    "Apply decisions…": "تنفيذ القرارات…",
    "Show what would move, then move the files marked remove. Nothing is deleted.": (
        "عرض ما سيُنقل، ثم نقل الملفات المعلَّمة للإزالة. لا يُحذف شيء."
    ),
    "This is the last group.": "هذه آخر مجموعة.",
    "Files {first} to {last} of {count} are shown. Left and Right go on to the others. Keep (K) "
    "marks all the others remove, those not shown included.": (
        "تُعرض الملفات من {first} إلى {last} من أصل {count}. ينتقل "
        + key("←/→")
        + " إلى بقية الملفات. الإبقاء ("
        + key("K")
        + ") يعلِّم كل الملفات الأخرى للإزالة، بما فيها غير المعروضة."
    ),
    "This is the first group.": "هذه أول مجموعة.",
    "Not done: every file of this group would be marked remove and none would be kept.": (
        "لم يُنفَّذ: ستُعلَّم كل ملفات هذه المجموعة للإزالة ولن يبقى أي ملف."
    ),
    "Not done: that file is no longer in the group.": "لم يُنفَّذ: لم يعد ذلك الملف في المجموعة.",
    "Nothing to take back or do again.": "لا يوجد ما يُتراجع عنه أو يُعاد.",
    "The decisions of that group are back as they were.": "عادت قرارات تلك المجموعة كما كانت.",
    "Reading the decisions": "جارٍ قراءة القرارات",
    "{groups} {groups:group|groups} decided, {files} {files:file|files} to remove, "
    "{size} to free": (
        "مجموعات محسومة: {groups}، ملفات للإزالة: {files}، المساحة الممكن تحريرها: {size}"
    ),
    "Saving your decision": "جارٍ حفظ قرارك",
    "Restoring your decisions": "جارٍ استعادة قراراتك",
    "Suggesting files to keep": "جارٍ اقتراح الملفات التي يُبقى عليها",
    "Suggestions made for {groups} {groups:group|groups}: keep {keep}, remove "
    "{remove}, undecided {undecided}. Your own decisions were not changed.": (
        "عدد المجموعات التي قُدّمت لها اقتراحات: {groups}؛ إبقاء: {keep}، إزالة: {remove}، "
        "غير محسوم: {undecided}. لم تتغير قراراتك أنت."
    ),
    # --- applying ---
    "Apply decisions": "تنفيذ القرارات",
    "Quarantine folder (default)": "مجلد العزل (الافتراضي)",
    "Recycle Bin / Trash": "سلة المحذوفات / سلة المهملات",
    "the quarantine folder": "مجلد العزل",
    "the Recycle Bin / Trash": "سلة المحذوفات / سلة المهملات",
    "Move the files": "نقل الملفات",
    "Reading what would move…": "جارٍ قراءة ما سيُنقل…",
    "Planning what would move": "جارٍ تحديد ما سيُنقل",
    "Nothing would move.": "لن يُنقل أي ملف.",
    "{count} {count:file|files} in {groups} {groups:group|groups} would move to "
    "{place}, freeing {size}.": (
        "سيُنقل {count} من الملفات في {groups} من المجموعات إلى {place}، وتُحرَّر مساحة {size}."
    ),
    "{path}\n    to {destination}": "{path}\n    إلى {destination}",
    "{path}\n    to the Recycle Bin / Trash": "{path}\n    إلى سلة المحذوفات / سلة المهملات",
    "and {count} more {count:file|files}": "وملفات أخرى عددها {count}",
    "{count} {count:group is|groups are} left alone (see the warnings).": (
        "مجموعات تُركت دون تغيير: {count} (انظر التحذيرات)."
    ),
    "Warnings:": "التحذيرات:",
    "Move {count} {count:file|files} ({size}) to the quarantine folder? Nothing is "
    "deleted, and the History page can bring the {count:file|files} back.": (
        "نقل {count} من الملفات ({size}) إلى مجلد العزل؟ لا يُحذف شيء، ويمكن إرجاع الملفات "
        "من صفحة «السجل»."
    ),
    "Move {count} {count:file|files} ({size}) to the Recycle Bin / Trash? Nothing is "
    "deleted directly, and the History page can bring the {count:file|files} back.": (
        "نقل {count} من الملفات ({size}) إلى سلة المحذوفات / سلة المهملات؟ لا يُحذف شيء "
        "مباشرة، ويمكن إرجاع الملفات من صفحة «السجل»."
    ),
    "Moving the files…": "جارٍ نقل الملفات…",
    "Moving the files marked remove": "جارٍ نقل الملفات المعلَّمة للإزالة",
    "Result": "النتيجة",
    "Moved {count} {count:file|files}, {size} freed.": (
        "الملفات المنقولة: {count}، المساحة المحررة: {size}."
    ),
    "{count} {count:file|files} {count:was left where it is|were left where they "
    "are}:": "بقيت {count} من الملفات في مكانها:",
    "- {path}: {state}, {reason}": "- {path}: {state}، {reason}",
    "moved": "نُقل",
    "left alone": "تُرك دون تغيير",
    "failed": "فشل",
    "needs your attention": "يحتاج إلى انتباهك",
    "To bring the files back, open the History page and press Undo for session {number}.": (
        "لإرجاع الملفات، افتح صفحة «السجل» واضغط «تراجع» للجلسة {number}."
    ),
    "Nothing was moved: {error}": "لم يُنقل أي ملف: {error}",
    # --- history ---
    "Nothing has been removed yet.": "لم تُزل أي ملفات بعد.",
    "Session": "الجلسة",
    "What": "العملية",
    "State": "الحالة",
    "When": "الوقت",
    "Files": "الملفات",
    "Space freed": "المساحة المحررة",
    "Problems": "المشكلات",
    "Details": "التفاصيل",
    "Reading the history": "جارٍ قراءة السجل",
    "Select a session first.": "اختر جلسة أولًا.",
    "Bring the files of this session back.": "إرجاع ملفات هذه الجلسة.",
    "Bring the files back": "إرجاع الملفات",
    "Bringing back the files of session {number}": "جارٍ إرجاع ملفات الجلسة {number}",
    "Nothing was brought back: {error}": "لم يُرجَع أي ملف: {error}",
    "the Recycle Bin": "سلة المحذوفات",
    "the Trash": "سلة المهملات",
    # Said of removed files, after "from" or "still in": their place for now.
    "where they were put": "مكانها المؤقت",
    "Undo of session {number}": "تراجع عن الجلسة {number}",
    "Removal": "إزالة",
    "Removal to the quarantine folder": "إزالة إلى مجلد العزل",
    "Removal to the Recycle Bin": "إزالة إلى سلة المحذوفات",
    "Removal to the Trash": "إزالة إلى سلة المهملات",
    "Planned": "مخطط لها",
    "Running": "قيد التنفيذ",
    "Done": "تمّت",
    "Partly done": "تمّت جزئيًا",
    "Cancelled": "أُلغيت",
    "Failed": "فشلت",
    "Undone": "تم التراجع عنها",
    "Partly undone": "تم التراجع عنها جزئيًا",
    "An undo cannot be undone. Remove the files again instead.": (
        "لا يمكن التراجع عن عملية تراجع. أزِل الملفات مرة أخرى بدلًا من ذلك."
    ),
    "This session was undone already.": "تم التراجع عن هذه الجلسة من قبل.",
    "This session has not finished.": "لم تنتهِ هذه الجلسة بعد.",
    "Nothing was moved in this session, so there is nothing to bring back.": (
        "لم يُنقل أي ملف في هذه الجلسة، فلا يوجد ما يُرجَع."
    ),
    "Wait for the running job to finish.": "انتظر حتى تنتهي المهمة الجارية.",
    "Bring back {count} {count:file|files} of session {number} from {place}? "
    "{count:It goes|They go} back to the {count:folder it was|folders they were} "
    "removed from. A file whose place is taken now comes back beside it with a new "
    "name; nothing is overwritten.": (
        "إرجاع ملفات الجلسة {number} (عددها {count}) من {place}؟" + _BRING_BACK_TAIL
    ),
    "Bring back the files of session {number} that are still in {place}? They go back to "
    "the folders they were removed from. A file whose place is taken now comes back beside "
    "it with a new name; nothing is overwritten.": (
        "إرجاع ملفات الجلسة {number} التي ما زالت في {place}؟" + _BRING_BACK_TAIL
    ),
    "Session {number}: {what}": "الجلسة {number}: {what}",
    "State: {state}": "الحالة: {state}",
    "Started: {time}": "البداية: {time}",
    "Finished: {time}": "النهاية: {time}",
    "Files moved: {count}": "الملفات المنقولة: {count}",
    "Space freed: {size}": "المساحة المحررة: {size}",
    "Files restored: {count}": "الملفات المستعادة: {count}",
    "Left alone: {count}": "المتروكة دون تغيير: {count}",
    "Failed: {count}": "التي فشلت: {count}",
    "Need your attention: {count}": "التي تحتاج إلى انتباهك: {count}",
    "No problems.": "لا توجد مشكلات.",
    "Restored {done} of {total} {total:file|files} of session {number}.": (
        "الملفات المستعادة من الجلسة {number}: {done} من {total}."
    ),
    "Came back beside the file now at its place, as {path}": (
        "عاد بجانب الملف الموجود الآن في مكانه، باسم {path}"
    ),
    "{count} {count:file|files} {count:needs|need} your attention; nothing was "
    "changed for {count:it|them}.": ("ملفات تحتاج إلى انتباهك: {count}؛ لم يُغيَّر فيها شيء."),
    "Problems:": "المشكلات:",
    # --- organizing ---
    "Organize": "تنظيم",
    "Choose the folder to organize into": "اختر المجلد الذي تُنظَّم الملفات داخله",
    "Organize the files": "تنظيم الملفات",
    "The folder the files are moved into": "المجلد الذي تُنقل الملفات إليه",
    "Choose…": "اختيار…",
    "Default template": "القالب الافتراضي",
    "The template is valid.": "القالب صالح.",
    "Fields you can use: {fields}": "الحقول المتاحة: {fields}",
    "Preview": "معاينة",
    "Organize…": "تنظيم…",
    "Choose a folder, then press Preview. Nothing changes yet.": (
        "اختر مجلدًا ثم اضغط «معاينة». لن يتغير شيء الآن."
    ),
    "Folder:": "المجلد:",
    "Template:": "القالب:",
    "What to organize has changed. Press Preview again.": (
        "تغيّر ما سيُنظَّم. اضغط «معاينة» مرة أخرى."
    ),
    "Checking the template…": "جارٍ فحص القالب…",
    "Checking the template": "جارٍ فحص القالب",
    "The template cannot be used: {reason}": "تعذّر استخدام القالب: {reason}",
    "Planning where the files would go": "جارٍ تحديد أماكن الملفات",
    "The table shows the first {shown} {shown:move|moves}; {count} more "
    "{count:is|are} not shown and will move as well.": (
        "يعرض الجدول أول {shown} من عمليات النقل؛ وهناك {count} أخرى غير معروضة ستُنقل أيضًا."
    ),
    "Organizing the files": "جارٍ تنظيم الملفات",
    "Source": "المصدر",
    "Destination": "الوجهة",
    "Date": "التاريخ",
    "Date from": "مصدر التاريخ",
    "Notes": "ملاحظات",
    "camera (EXIF)": "الكاميرا (بيانات الصورة)",
    "video or audio file": "ملف الفيديو أو الصوت",
    "file name": "اسم الملف",
    "modified time": "وقت التعديل",
    "Date conflict: {detail}": "تعارض في التاريخ: {detail}",
    "Name changed: {detail}": "تغيّر الاسم: {detail}",
    "Files to move: {count}; folders: {folders}; in place already: {in_place}; not moved: "
    "{refused}.": (
        "الملفات التي ستُنقل: {count}؛ المجلدات: {folders}؛ الموجودة في مكانها أصلًا: "
        "{in_place}؛ التي لن تُنقل: {refused}."
    ),
    "{path}: in place already": "{path}: موجود في مكانه أصلًا",
    "Move {count} {count:file|files} into {folder}? Every move is logged first, "
    "nothing is overwritten or deleted, and the History page can put the {count:file "
    "back where it was|files back where they were}.": (
        "نقل {count} من الملفات إلى {folder}؟ يُسجَّل كل نقل قبل تنفيذه، ولا يُكتب فوق أي "
        "ملف ولا يُحذف شيء، ويمكن إعادة الملفات إلى أماكنها من صفحة «السجل»."
    ),
    "Moved {done} of {total} {total:file|files} into {folder}.": (
        "الملفات المنقولة إلى {folder}: {done} من {total}."
    ),
    "{count} {count:file|files} went to another drive: {count:it was|they were} "
    "copied and checked, and the {count:original is|originals are} in the quarantine "
    "folder.": ("ملفات ذهبت إلى قرص آخر: {count}؛ نُسخت وفُحصت، وأصولها في مجلد العزل."),
    "To put the files back, open the History page and press Undo for session {number}.": (
        "لإعادة الملفات إلى أماكنها، افتح صفحة «السجل» واضغط «تراجع» للجلسة {number}."
    ),
    "Organizing into {folder}": "تنظيم إلى {folder}",
    "Template: {template}": "القالب: {template}",
    "Put back the files of session {number} that are still where organizing moved them? "
    "They go back to the folders they were in before. A file whose place is taken now comes "
    "back beside it with a new name; nothing is overwritten.": (
        "إعادة ملفات الجلسة {number} التي ما زالت حيث نقلها التنظيم؟ تعود الملفات إلى "
        "المجلدات التي كانت فيها، والملف الذي صار مكانه مشغولًا يعود بجانبه باسم جديد؛ "
        "ولا يُكتب فوق أي ملف."
    ),
    "Put back {count} {count:file|files} of session {number} where {count:it "
    "was|they were} before organizing? A file whose place is taken now comes back "
    "beside it with a new name; nothing is overwritten.": (
        "إعادة ملفات الجلسة {number} (عددها {count}) إلى أماكنها قبل التنظيم؟ والملف الذي "
        "صار مكانه مشغولًا يعود بجانبه باسم جديد؛ ولا يُكتب فوق أي ملف."
    ),
    # --- importing ---
    "Import": "استيراد",
    "Import…": "استيراد…",
    "Import the files": "استيراد الملفات",
    "Importing the files": "جارٍ استيراد الملفات",
    "Importing from {source}": "استيراد من {source}",
    "Source:": "المصدر:",
    "Not copied:": "ما لن يُنسخ:",
    "Choose the card or folder to import from": "اختر البطاقة أو المجلد الذي يُستورد منه",
    "Choose the folder to import into": "اختر المجلد الذي تُستورد الملفات إليه",
    "The card or folder to copy from": "البطاقة أو المجلد الذي يُنسخ منه",
    "The folder the files are copied into": "المجلد الذي تُنسخ الملفات إليه",
    "Choose the source and the folder, then press Preview. Nothing changes yet.": (
        "اختر المصدر والمجلد ثم اضغط «معاينة». لن يتغير شيء الآن."
    ),
    "The source, the folder or the template changed. Press Preview again.": (
        "تغيّر المصدر أو المجلد أو القالب. اضغط «معاينة» مرة أخرى."
    ),
    "Reading what is new on the source…": "جارٍ قراءة الجديد في المصدر…",
    "Looking for new files to import": "جارٍ البحث عن ملفات جديدة للاستيراد",
    "The table shows the first {shown} {shown:file|files}; {count} more "
    "{count:is|are} not shown and will be copied as well.": (
        "يعرض الجدول أول {shown} من الملفات؛ وهناك {count} أخرى غير معروضة ستُنسخ أيضًا."
    ),
    "Copying the files…": "جارٍ نسخ الملفات…",
    "Nothing was copied: {error}": "لم يُنسخ شيء: {error}",
    "Nothing new to import. Already in the library: {known}; repeated in the source: "
    "{repeats}; not copied: {refused}.": (
        "لا جديد للاستيراد. الموجود في المكتبة أصلًا: {known}؛ المكرر في المصدر: {repeats}؛ "
        "الذي لن يُنسخ: {refused}."
    ),
    "New files: {count} ({size}); already in the library: {known}; repeated in the source: "
    "{repeats}; not copied: {refused}.": (
        "الملفات الجديدة: {count} ({size})؛ الموجودة في المكتبة أصلًا: {known}؛ المكررة في "
        "المصدر: {repeats}؛ التي لن تُنسخ: {refused}."
    ),
    "{path}: already in the library as {match}": "{path}: موجود في المكتبة أصلًا باسم {match}",
    "{path}: same content as {match}": "{path}: محتواه مطابق لمحتوى {match}",
    "{subject}: not looked into, {detail}": "{subject}: لم يُفحص، {detail}",
    "Copy {count} new {count:file|files} ({size}) from {source} into {folder}? Every "
    "copy is checked and logged first, nothing is overwritten, and the source is not "
    "changed. The History page can take the {count:copy|copies} back.": (
        "نسخ {count} من الملفات الجديدة ({size}) من {source} إلى {folder}؟ يُسجَّل كل نسخ قبل "
        "تنفيذه ويُفحص، ولا يُكتب فوق أي ملف، ولا يتغير المصدر. ويمكن إرجاع النسخ من صفحة "
        "«السجل»."
    ),
    "Copied {done} of {total} {total:file|files} into {folder}.": (
        "الملفات المنسوخة إلى {folder}: {done} من {total}."
    ),
    "The import stopped: {reason}": "توقف الاستيراد: {reason}",
    "{count} {count:file|files} {count:was|were} not reached. Preview and import again to go on.": (
        "ملفات لم يصل إليها الاستيراد: {count}. اضغط «معاينة» ثم استورد مرة أخرى للمتابعة."
    ),
    "{count} {count:file|files} {count:was|were} not copied:": "ملفات لم تُنسخ: {count}",
    "To take the copies back, open the History page and press Undo for session {number}. "
    "The source is not touched.": (
        "لإرجاع النسخ، افتح صفحة «السجل» واضغط «تراجع» للجلسة {number}. ولا يُمسّ المصدر."
    ),
    "Files copied: {count}": "الملفات المنسوخة: {count}",
    "Copied into: {folder}": "نُسخت إلى: {folder}",
    "Stopped: {reason}": "توقف: {reason}",
    "Take back the imported copies of session {number} that are still there? They go to the "
    "quarantine folder of the folder they were copied into. The source you imported from is "
    "not touched.": (
        "إرجاع النسخ المستوردة في الجلسة {number} التي ما زالت موجودة؟ تذهب إلى مجلد العزل "
        "الخاص بالمجلد الذي نُسخت إليه، ولا يُمسّ المصدر الذي استوردتَ منه."
    ),
    "Take back {count} imported {count:file|files} of session {number}? The "
    "{count:copy goes|copies go} to the quarantine folder of the folder {count:it "
    "was|they were} copied into. The source you imported from is not touched.": (
        "إرجاع ملفات الجلسة {number} المستوردة (عددها {count})؟ تذهب النسخ إلى مجلد العزل "
        "الخاص بالمجلد الذي نُسخت إليه، ولا يُمسّ المصدر الذي استوردتَ منه."
    ),
    # --- videos: the pages, the list, the player and the details ---
    "Similar videos": "الفيديوهات المتشابهة",
    "Clips": "المقاطع المقتطعة",
    "Find similar videos": "البحث عن الفيديوهات المتشابهة",
    "Find clips": "البحث عن المقاطع المقتطعة",
    "Finding similar videos": "جارٍ البحث عن الفيديوهات المتشابهة",
    "Finding clips": "جارٍ البحث عن المقاطع المقتطعة",
    "Search the library again for this kind of group.": (
        "البحث في المكتبة من جديد عن هذا النوع من المجموعات."
    ),
    "No similar videos were found.": "لم يُعثر على فيديوهات متشابهة.",
    "No clips of longer videos were found.": "لم يُعثر على مقاطع مقتطعة من فيديوهات أطول.",
    "Videos cannot be read: {problem}. Install {program} ({site}, or your system's "
    "packages), or set {setting} and {other} in the library's {file}, then open the window "
    "again.": (
        "لا يمكن قراءة الفيديوهات: {problem}. ثبّت {program} (من {site} أو من حزم نظامك)، "
        "أو اضبط {setting} و{other} في الملف {file} الخاص بالمكتبة، ثم افتح النافذة من جديد."
    ),
    "{groups} {groups:group|groups} of similar videos among {videos} "
    "{videos:video|videos} compared.": (
        "مجموعات الفيديوهات المتشابهة: {groups}، من بين الفيديوهات التي قورنت: {videos}."
    ),
    "Matched by their sound only (look at them before deciding): {count}": (
        "ما تطابق بصوته فقط (انظر إليه قبل أن تقرر): {count}"
    ),
    "{clips} {clips:clip|clips} found in {groups} longer {groups:video|videos}, "
    "among {videos} {videos:video|videos} compared.": (
        "المقاطع التي عُثر عليها: {clips}، في فيديوهات أطول عددها {groups}، من بين "
        "الفيديوهات التي قورنت: {videos}."
    ),
    "Videos that could not be read: {count}": "فيديوهات تعذّرت قراءتها: {count}",
    "{count} {count:group|groups} found.": "المجموعات التي عُثر عليها: {count}.",
    "Keys: Left/Right other file · K keep this, remove the others · Shift+K keep this only · "
    "R remove · U undecided · Space play/pause · Down/J next group · Up/F previous group · "
    "Ctrl+Z undo · Ctrl+Y redo": (
        "المفاتيح: "
        + key("←/→")
        + " ملف آخر · "
        + key("K")
        + " إبقاء هذا وإزالة الباقي · "
        + key("Shift+K")
        + " إبقاء هذا فقط · "
        + key("R")
        + " إزالة · "
        + key("U")
        + " غير محسوم · المسافة: تشغيل أو إيقاف مؤقت · "
        + key("↓")
        + " أو "
        + key("J")
        + ": المجموعة التالية · "
        + key("↑")
        + " أو "
        + key("F")
        + ": المجموعة السابقة · "
        + key("Ctrl+Z")
        + " تراجع · "
        + key("Ctrl+Y")
        + " إعادة"
    ),
    "clip {range}": "مقطع {range}",
    "full video {length}": "الفيديو الكامل {length}",
    "{length} sound only": "{length} بالصوت فقط",
    "The full video ({length})": "الفيديو الكامل ({length})",
    "A clip: {range} of the full video": "مقطع: {range} من الفيديو الكامل",
    "A clip of the full video": "مقطع من الفيديو الكامل",
    "Sound only: the same sound from start to end, but another picture. It is never removed "
    "automatically: look at it before deciding.": (
        "بالصوت فقط: الصوت نفسه من البداية إلى النهاية، لكن الصورة مختلفة. لا يُزال تلقائيًا "
        "أبدًا: انظر إليه قبل أن تقرر."
    ),
    "The video the others were compared with": "الفيديو الذي قورنت به الفيديوهات الأخرى",
    "A copy: the same picture": "نسخة: الصورة نفسها",
    "Back": "رجوع",
    "Forward": "تقدّم",
    "Play": "تشغيل",
    "Pause": "إيقاف مؤقت",
    "Half a second back": "نصف ثانية إلى الوراء",
    "Half a second forward": "نصف ثانية إلى الأمام",
    "Play or pause (Space). Pictures only, a few a second, without sound.": (
        "تشغيل أو إيقاف مؤقت (المسافة). صور فقط، بضع صور في الثانية، بلا صوت."
    ),
    "Not in this clip, which shows {range} of the full video.": (
        "خارج هذا المقطع، فهو يعرض {range} من الفيديو الكامل."
    ),
    "This video cannot be played: {reason}": "لا يمكن تشغيل هذا الفيديو: {reason}",
    "Length": "المدة",
    "Frame rate": "معدل الإطارات",
    "Video codec": "ترميز الصورة",
    "Sound codec": "ترميز الصوت",
    "Bit rate": "معدل البت",
    "Rotation": "التدوير",
    "Goes with": "يرافق",
    "{seconds} {seconds:second|seconds}": "الثواني: {seconds}",
    "{fps} {fps:frame|frames} a second": "إطارات في الثانية: {fps}",
    "{count} {count:bit|bits} a second": "بت في الثانية: {count}",
    "no sound": "بلا صوت",
    "none": "لا شيء",
    "turned {degrees}° clockwise": "مُدار {degrees}° باتجاه عقارب الساعة",
    "Live Photo with {name}": "صورة حية مع {name}",
    "edited copy of {name}": "نسخة معدّلة من {name}",
    "original of {name}": "الأصل لـ {name}",
    "    goes with {name}: a Live Photo's movie moves with its photo": (
        "    يرافق {name}: فيديو الصورة الحية ينتقل مع صورتها"
    ),
    # --- the stages of finding videos ---
    "Looking at the pictures of each video": "النظر في صور كل فيديو",
    "Loading what is known of the videos": "تحميل ما هو معروف عن الفيديوهات",
    "Listening to the sound of each file": "الاستماع إلى صوت كل ملف",
    "Comparing videos": "مقارنة الفيديوهات",
    "Comparing the sound of videos": "مقارنة أصوات الفيديوهات",
    "Reading the details of the files": "قراءة تفاصيل الملفات",
    # --- sound files: the pages, the list and the details ---
    "Similar sounds": "الأصوات المتشابهة",
    "Voice notes": "الرسائل الصوتية",
    "Same tags": "الوسوم نفسها",
    "Find similar sounds": "البحث عن الأصوات المتشابهة",
    "Finding similar sounds": "جارٍ البحث عن الأصوات المتشابهة",
    "One search fills three pages: Similar sounds, Voice notes and Same tags.": (
        "بحث واحد يملأ ثلاث صفحات: «الأصوات المتشابهة» و«الرسائل الصوتية» و«الوسوم نفسها»."
    ),
    "{groups} {groups:group, only a hint|groups, only hints}": (
        "عدد المجموعات: {groups}، وهي إشارات فقط"
    ),
    "{count} {count:file|files}": "عدد الملفات: {count}",
    "No copies of one recording were found.": "لم يُعثر على نسخ من تسجيل واحد.",
    "No copies of voice notes were found.": "لم يُعثر على نسخ من رسائل صوتية.",
    "No other files with the same artist and title were found.": (
        "لم يُعثر على ملفات أخرى لها الفنان والعنوان نفسهما."
    ),
    "Sound files cannot be read: {problem}. Install {program} ({site}, or your system's "
    "packages), or set {setting} and {other} in the library's {file}, then open the window "
    "again.": (
        "لا يمكن قراءة الملفات الصوتية: {problem}. ثبّت {program} (من {site} أو من حزم نظامك)، "
        "أو اضبط {setting} و{other} في الملف {file} الخاص بالمكتبة، ثم افتح النافذة من جديد."
    ),
    "the file holds no picture": "لا توجد صورة في الملف",
    "Among {files} sound {files:file|files}: {groups} {groups:group|groups} on "
    "Similar sounds, {voice} on Voice notes, {hints} on Same tags.": (
        "من بين الملفات الصوتية ({files})، المجموعات في «الأصوات المتشابهة»: {groups}، وفي "
        "«الرسائل الصوتية»: {voice}، وفي «الوسوم نفسها»: {hints}."
    ),
    "Sound files that could not be read: {count}": "ملفات صوتية تعذّرت قراءتها: {count}",
    "These files are only alike by their tags: the same artist and title. Their sound was not "
    "found to be the same, and nothing here is ever marked for removal by itself. Listen, then "
    "decide.": (
        "تتشابه هذه الملفات في وسومها فقط: الفنان والعنوان نفسهما. لم يتبيّن أن صوتها واحد، "
        "ولا يُعلَّم أي شيء هنا للإزالة تلقائيًا أبدًا. استمع ثم قرر."
    ),
    "Format": "الصيغة",
    "Lossless": "بلا فقد",
    "Sample rate": "معدل العينات",
    "Channels": "القنوات",
    "mono": "أحادي",
    "stereo": "مجسّم",
    "yes": "نعم",
    "no": "لا",
    "Artist": "الفنان",
    "Title": "العنوان",
    "Album": "الألبوم",
    "Track": "رقم المقطوعة",
    "Cover": "الغلاف",
    # --- how sound files match, and what to listen for ---
    "The file the others were compared with": "الملف الذي قورنت به الملفات الأخرى",
    "A copy: the same recording": "نسخة: التسجيل نفسه",
    "Nearly the same sound": "الصوت نفسه تقريبًا",
    "starts {seconds} s later": "يبدأ متأخرًا بمقدار {seconds} ثانية",
    "starts {seconds} s earlier": "يبدأ مبكرًا بمقدار {seconds} ثانية",
    "holds {percent}% of the compared file": "فيه {percent}% من الملف الذي قورن به",
    "{percent}% of it is not in the compared file": "{percent}% منه ليس في الملف الذي قورن به",
    "The lengths differ a lot: probably not the same recording": (
        "المدتان مختلفتان كثيرًا: ليس التسجيل نفسه على الأرجح"
    ),
    "The same artist and title in the tags; the sound was not compared": (
        "الفنان والعنوان نفسهما في الوسوم؛ ولم يُقارن الصوت"
    ),
    "kept: has sound the others lack": "أُبقي عليه: فيه صوت ليس في الملفات الأخرى",
    "has sound the kept file lacks: check before removing": (
        "فيه صوت ليس في الملف المُبقى عليه: تحقق قبل الإزالة"
    ),
    "may have sound the kept file lacks: check before removing": (
        "قد يكون فيه صوت ليس في الملف المُبقى عليه: تحقق قبل الإزالة"
    ),
    "has sound the compared file lacks: check before removing": (
        "فيه صوت ليس في الملف الذي قورن به: تحقق قبل الإزالة"
    ),
    "nearly the same sound: listen before deciding": "الصوت نفسه تقريبًا: استمع قبل أن تقرر",
    "same artist and title in the tags, sound not compared: listen before deciding": (
        "الفنان والعنوان نفسهما في الوسوم ولم يُقارن الصوت: استمع قبل أن تقرر"
    ),
    # --- the stages of sounds, tags, organizing and importing ---
    "Preparing the sounds to be compared": "تجهيز الأصوات للمقارنة",
    "Comparing sound files": "مقارنة الملفات الصوتية",
    "Comparing tags": "مقارنة الوسوم",
    "Checking the tags": "فحص الوسوم",
    "Looking for tags to fix": "البحث عن وسوم يمكن إصلاحها",
    "Fixing tags": "إصلاح الوسوم",
    "Working out the new places": "تحديد الأماكن الجديدة",
    "Comparing with the library": "المقارنة مع المكتبة",
    "Copying the files": "نسخ الملفات",
    # --- the A/B player of sound files ---
    "Keys: Space play/pause · 1–9 or Left/Right other file, at the same moment · K keep this, "
    "remove the others · Shift+K keep this only · R remove · U undecided · Down/J next group · "
    "Up/F previous group · Ctrl+Z undo · Ctrl+Y redo": (
        f"المفاتيح: المسافة: تشغيل أو إيقاف مؤقت · {key('1–9')} أو {key('←/→')} ملف آخر عند اللحظة "
        f"نفسها · {key('K')} إبقاء هذا وإزالة الباقي · {key('Shift+K')} إبقاء هذا فقط · {key('R')} "
        f"إزالة · {key('U')} غير محسوم · {key('↓')} أو {key('J')}: المجموعة التالية · {key('↑')} "
        f"أو {key('F')}: المجموعة السابقة · {key('Ctrl+Z')} تراجع · {key('Ctrl+Y')} إعادة"
    ),
    "Down or J: next group. Up or F: previous group.": (
        f"{key('↓')} أو {key('J')}: المجموعة التالية. {key('↑')} أو {key('F')}: المجموعة السابقة."
    ),
    "silent": "صامت",
    "peak {level} dB": "الذروة {level} ديسيبل",
    "Nothing is heard: this computer has no sound output.": (
        "لا يُسمع شيء: لا يوجد مخرج صوت في هذا الجهاز."
    ),
    "Nothing is heard: none of these programs is installed: {programs}.": (
        "لا يُسمع شيء: لم يُثبَّت أي من هذه البرامج: {programs}."
    ),
    "Nothing is heard: the sound output does not work.": "لا يُسمع شيء: مخرج الصوت لا يعمل.",
    "The waveforms and the position still work.": "رسوم الصوت وموضع التشغيل يعملان مع ذلك.",
    "Five seconds back": "خمس ثوانٍ إلى الوراء",
    "Five seconds forward": "خمس ثوانٍ إلى الأمام",
    "Play or pause (Space). The keys 1 to 9 switch to another file.": (
        f"تشغيل أو إيقاف مؤقت (المسافة). المفاتيح {key('1–9')} تنتقل إلى ملف آخر."
    ),
    "No cover": "بلا غلاف",
    "Reading the sound…": "جارٍ قراءة الصوت…",
    "File {number}: {name}": "الملف {number}: {name}",
    "File {number}, {name}: {reason}": "الملف {number}، {name}: {reason}",
    "These files are not equally loud. The louder one can seem to sound better.": (
        "شدة الصوت ليست واحدة في هذه الملفات. وقد يبدو الأعلى صوتًا أفضل."
    ),
    "The waveform cannot be shown: {reason}": "لا يمكن عرض رسم الصوت: {reason}",
    "This file cannot be played: {reason}": "لا يمكن تشغيل هذا الملف: {reason}",
    # --- organizing music ---
    "Photos and videos": "الصور والفيديوهات",
    "Into folders by their dates.": "في مجلدات بحسب تواريخها.",
    "Music": "الموسيقى",
    "Into folders by the tags: artist, album, title.": (
        "في مجلدات بحسب الوسوم: الفنان والألبوم والعنوان."
    ),
    "Also move files without artist, album and title (voice notes, recordings)": (
        "انقل أيضًا الملفات التي بلا فنان ولا ألبوم ولا عنوان (رسائل صوتية وتسجيلات)"
    ),
    "Without artist, album and title (voice notes, recordings), so they stay: {count}": (
        "بلا فنان ولا ألبوم ولا عنوان (رسائل صوتية وتسجيلات)، فتبقى في أماكنها: {count}"
    ),
    "Their tags could not be read, so they stay: {count}": (
        "تعذّرت قراءة وسومها، فتبقى في أماكنها: {count}"
    ),
    "Folders where covers, lyrics or playlists stay behind, as only the songs are moved: {count}": (
        "مجلدات تبقى فيها أغلفة أو كلمات أغانٍ أو قوائم تشغيل، لأن الأغاني وحدها تُنقل: {count}"
    ),
    # --- the history of music and tags ---
    "Tags fixed": "إصلاح الوسوم",
    "Music organized into {folder}": "تنظيم الموسيقى إلى {folder}",
    "Bring back the originals of session {number} that are still in the quarantine folder? "
    "They take their places again, with the tags they had. The files with the fixed tags go "
    "to the quarantine folder; nothing is overwritten or deleted.": (
        "إرجاع أصول الجلسة {number} التي ما زالت في مجلد العزل؟ تعود إلى أماكنها بوسومها "
        "السابقة، وتذهب الملفات ذات الوسوم المُصلَحة إلى مجلد العزل؛ ولا يُكتب فوق أي ملف ولا "
        "يُحذف."
    ),
    "Bring back the {count:original|originals} of {count} {count:file|files} of "
    "session {number}, with the tags {count:it|they} had before? The "
    "{count:file|files} with the fixed tags {count:goes|go} to the quarantine "
    "folder; nothing is overwritten or deleted.": (
        "إرجاع أصول ملفات الجلسة {number} (عددها {count}) بوسومها السابقة؟ وتذهب الملفات ذات "
        "الوسوم المُصلَحة إلى مجلد العزل؛ ولا يُكتب فوق أي ملف ولا يُحذف."
    ),
    "Files whose tags were fixed: {count}": "الملفات التي أُصلحت وسومها: {count}",
    "The originals are in the quarantine folder.": "الأصول في مجلد العزل.",
    "Files with their old tags again: {count}": "الملفات التي عادت إليها وسومها السابقة: {count}",
    "The old tags are back in {done} of {total} {total:file|files} of session {number}.": (
        "الملفات التي عادت إليها وسومها السابقة من الجلسة {number}: {done} من {total}."
    ),
    # --- the Tags page ---
    "Tags": "الوسوم",
    "Fix the tags": "إصلاح الوسوم",
    "Looks for missing and uneven tags in the sound files of the library, and proposes fixes. "
    "No text is ever changed by itself.": (
        "تبحث هذه الصفحة عن الوسوم الناقصة وغير المتسقة في الملفات الصوتية بالمكتبة، وتقترح "
        "إصلاحات. ولا يتغير أي نص تلقائيًا أبدًا."
    ),
    "Check the tags": "افحص الوسوم",
    "Tick all": "تحديد الكل",
    "Tick none": "إلغاء التحديد",
    "Fix the ticked tags…": "إصلاح الوسوم المحددة…",
    "Press Check the tags. Nothing is changed by looking.": (
        "اضغط «افحص الوسوم». الفحص لا يغيّر شيئًا."
    ),
    "Press Check the tags again to see what is left.": "اضغط «افحص الوسوم» مرة أخرى لترى ما بقي.",
    "Reading the tags…": "جارٍ قراءة الوسوم…",
    "No tag was changed: {error}": "لم يتغير أي وسم: {error}",
    "Tag": "الوسم",
    "Old text": "النص القديم",
    "New text": "النص الجديد",
    "File": "الملف",
    "Why": "السبب",
    "Album artist": "فنان الألبوم",
    "Genre": "النوع",
    "The text was read in the wrong character set": "قُرئ النص بترميز خاطئ",
    "Other files write the same name this way": "ملفات أخرى تكتب الاسم نفسه هكذا",
    "it looks the same, but is stored in another form": "يبدو النص واحدًا، لكنه مخزَّن بصيغة أخرى",
    ", ": "، ",
    "one folder when music is organized": "مجلد واحد عند تنظيم الموسيقى",
    "separate folders when music is organized": "مجلدات منفصلة عند تنظيم الموسيقى",
    "disc {number}": "القرص {number}",
    "missing: {numbers}": "الناقص: {numbers}",
    "more than once: {numbers}": "المكرر: {numbers}",
    "Without artist, album and title (voice notes, recordings): {count}. Organize leaves them "
    "where they are.": (
        "بلا فنان ولا ألبوم ولا عنوان (رسائل صوتية وتسجيلات): {count}. يتركها التنظيم في أماكنها."
    ),
    "Songs without a title: {count}": "أغانٍ بلا عنوان: {count}",
    "Songs without an artist: {count}": "أغانٍ بلا فنان: {count}",
    "Songs without an album: {count}": "أغانٍ بلا ألبوم: {count}",
    "Songs without a track number: {count}": "أغانٍ بلا رقم مقطوعة: {count}",
    "Names written in more than one way: {count}": "أسماء كُتبت بأكثر من طريقة: {count}",
    "Albums with missing or repeated track numbers: {count}": (
        "ألبومات فيها أرقام مقطوعات ناقصة أو مكررة: {count}"
    ),
    "Nothing is missing or uneven in the tags.": "لا نقص ولا اختلاف في الوسوم.",
    "Left as they are: {count}": "بقيت كما هي: {count}",
    "Sound files looked at: {files}; files with a proposed fix: {count}.": (
        "الملفات الصوتية التي فُحصت: {files}، والملفات التي لها إصلاح مقترح: {count}."
    ),
    "Tick the fixes you want. Nothing is changed before that.": (
        "حدّد الإصلاحات التي تريدها. لا يتغير شيء قبل ذلك."
    ),
    "Where two spellings are used equally often, the one proposed is a guess.": (
        "إذا تساوى استعمال كتابتين للاسم فالمقترح مجرد تخمين."
    ),
    "Change {tags} {tags:tag|tags} in {files} {files:file|files}? For each file a "
    "copy with the new tags is made and checked, then it takes the file's place. The "
    "{files:original goes|originals go} to the quarantine folder, and the History "
    "page can bring {files:it|them} back.": (
        "تغيير الوسوم (عددها {tags}) في الملفات (عددها {files})؟ تُصنع لكل ملف نسخة بالوسوم "
        "الجديدة وتُفحص ثم تأخذ مكان الملف. وتذهب الأصول إلى مجلد العزل، ويمكن إرجاعها من صفحة "
        "«السجل»."
    ),
    "The tags of {done} of {total} {total:file|files} were fixed.": (
        "الملفات التي أُصلحت وسومها: {done} من {total}."
    ),
    "Files that were not reached: {count}": "ملفات لم يصل إليها الدور: {count}",
    "The originals are in the quarantine folder. To bring them back, open the History page "
    "and press Undo for session {number}.": (
        "الأصول في مجلد العزل. ولإرجاعها افتح صفحة «السجل» واضغط «تراجع» للجلسة {number}."
    ),
    # --- why the tags of a file stay as they were ---
    "the tags of this kind of file cannot be changed safely": (
        "لا يمكن تغيير وسوم هذا النوع من الملفات بأمان"
    ),
    "the file has other names (hard links), which would keep the old tags": (
        "للملف أسماء أخرى (روابط صلبة) كانت ستبقى بالوسوم القديمة"
    ),
    "the file has these tags already": "هذه الوسوم موجودة في الملف بالفعل",
    "this text cannot be written into a tag": "لا يمكن كتابة هذا النص في وسم",
    "a copy with the new tags would not be the same otherwise": (
        "النسخة ذات الوسوم الجديدة ستختلف عن الأصل في غير الوسوم"
    ),
    "a copy with the new tags would not have the same sound": (
        "لن يكون صوت النسخة ذات الوسوم الجديدة مطابقًا"
    ),
    "a copy with the new tags would not have the same cover": (
        "لن يكون غلاف النسخة ذات الوسوم الجديدة مطابقًا"
    ),
    "a copy with the new tags would not have the same length": (
        "لن تكون مدة النسخة ذات الوسوم الجديدة مطابقة"
    ),
    "a copy with the new tags would not have the same chapters": (
        "لن تكون فصول النسخة ذات الوسوم الجديدة مطابقة"
    ),
    "other tags of the file would be lost": "ستُفقد وسوم أخرى في الملف",
    "the new tags could not be written": "تعذّرت كتابة الوسوم الجديدة",
    "the file is broken or cannot be read": "الملف تالف أو تتعذر قراءته",
    "the file has changed since the last scan: scan again": (
        "تغيّر الملف منذ آخر فحص: افحص المكتبة مرة أخرى"
    ),
    "the file is not in the library any more": "لم يعد الملف في المكتبة",
    "the file is not there any more": "لم يعد الملف في مكانه",
    "there is not enough free space on the drive": "لا توجد مساحة كافية على القرص",
    "the folder is switched off in the library": "المجلد معطَّل في المكتبة",
    "the folder is read-only": "المجلد للقراءة فقط",
    "the file is read-only": "الملف للقراءة فقط",
    "the file is only in the cloud, not on this drive": (
        "الملف في التخزين السحابي فقط، وليس على هذا القرص"
    ),
    "FFmpeg cannot be used": "لا يمكن استخدام برنامج قراءة الصوت والفيديو",
    # --- the Rules page ---
    "Rules": "القواعد",
    "Rules suggest which file of a group to keep. Your own decisions always win, and no rule "
    "can change what protects files.": (
        "تقترح القواعد الملف الذي يُبقى عليه من كل مجموعة. قراراتك تغلبها دائمًا، ولا تستطيع "
        "قاعدة تغيير ما يحمي الملفات."
    ),
    "Kind of group:": "نوع المجموعة:",
    "In order: each before everything after it": "بالترتيب: كل قاعدة تسبق كل ما بعدها",
    "Weighed together": "تُوزن معًا",
    "● Changed": "● مغيَّرة",
    "Warning: {cost}": "تنبيه: {cost}",
    "🔒 Cannot be changed: {why}.": "🔒 لا يمكن تغييرها: {why}.",
    "Off": "متوقفة",
    "Low": "ضعيفة",
    "Normal": "عادية",
    "High": "قوية",
    "First": "أولًا",
    "Keep first": "يُبقى عليها أولًا",
    "Give up first": "يُستغنى عنها أولًا",
    "A folder name, such as {example}": "اسم مجلد، مثل {example}",
    "Add": "أضف",
    "Choose a folder…": "اختر مجلدًا…",
    "Choose a folder": "اختر مجلدًا",
    "Remove from the list": "أزِل من القائمة",
    "My folders come first": "مجلداتي أولًا",
    "The two lists then count before quality: a poorer copy in a good folder can be kept "
    "instead of the better one.": (
        "تسبق القائمتان الجودةَ حينئذ: فقد يُبقى على نسخة أضعف في مجلد جيد بدل الأفضل."
    ),
    "Taken off both lists: {names}": "أُخرجت من القائمتين: {names}",
    "This is not the name of a folder: {name}": "هذا ليس اسم مجلد: {name}",
    "Folders": "المجلدات",
    "What would change": "ما الذي سيتغير",
    "Press Try to see what would change. Nothing is saved.": (
        "اضغط «جرّب» لترى ما سيتغير. لا يُحفظ شيء."
    ),
    "built in": "مضمَّن في البرنامج",
    "from {file}": "من {file}",
    "added by you": "أضفته أنت",
    "{folder} ({source})": "{folder} (المصدر: {source})",
    "{folder} and everything below it ({source})": "{folder} وكل ما تحته (المصدر: {source})",
    "Try": "جرّب",
    "Save": "احفظ",
    "Discard changes": "تجاهل التغييرات",
    "Back to the built-in rules": "العودة إلى القواعد المضمَّنة",
    "Back to the built-in rules.": "العودة إلى القواعد المضمَّنة.",
    "Changes not tried and not saved.": "تغييرات لم تُجرَّب ولم تُحفظ.",
    "Changes tried, but not saved.": "تغييرات جُرِّبت ولم تُحفظ.",
    "No unsaved changes.": "لا توجد تغييرات غير محفوظة.",
    "Also not saved: {kinds}.": "غير محفوظ أيضًا: {kinds}.",
    "Saved. Decisions have not changed yet: suggest again to use it.": (
        "حُفظت. لم تتغير القرارات بعد: أعد الاقتراح للعمل بها."
    ),
    "Suggest again": "أعد الاقتراح",
    "Suggested again. To keep: {keep}. To remove: {remove}. Undecided: {undecided}. Your own "
    "decisions were not changed.": (
        "أُعيد الاقتراح. للإبقاء: {keep}. للإزالة: {remove}. غير محسوم: {undecided}. لم تتغير "
        "قراراتك."
    ),
    "Reading the rules": "قراءة القواعد",
    "Trying the rules": "تجربة القواعد",
    "Saving the rules": "حفظ القواعد",
    "Go back to the built-in rules for every kind…": ("العودة إلى القواعد المضمَّنة لكل الأنواع…"),
    "Go back to the built-in rules for every kind of group? A copy of the damaged file is "
    "kept beside it.": (
        "العودة إلى القواعد المضمَّنة لكل أنواع المجموعات؟ تُحفظ نسخة من الملف التالف بجانبه."
    ),
    "Changes to the rules are not saved ({kinds}). Close without saving?": (
        "تغييرات القواعد غير محفوظة ({kinds}). هل تغلق دون حفظ؟"
    ),
    # --- what a preview says ---
    "Groups that would keep another file: {count}": "مجموعات سيُبقى فيها على ملف آخر: {count}",
    "Groups looked at: {count}": "المجموعات التي فُحصت: {count}",
    "Groups that keep the same files but mark others for removal: {count}": (
        "مجموعات تُبقي على الملفات نفسها وتُعلِّم غيرها للإزالة: {count}"
    ),
    "Groups that stay as you decided them: {count}": "مجموعات تبقى كما قررتها أنت: {count}",
    "Groups with no suggestion yet: {count}": "مجموعات لا اقتراح فيها بعد: {count}",
    "Examples shown: {shown} of {count}": "الأمثلة المعروضة: {shown} من {count}",
    "Group {number}": "المجموعة {number}",
    "Kept now:": "المُبقى عليه الآن:",
    "Kept then:": "المُبقى عليه بعدئذ:",
    "Why: {reason}": "السبب: {reason}",
    "nothing else": "لا شيء غيره",
    # --- why a rule cannot be changed, and what is special about a kind ---
    "a file there cannot be removed anyway, so it has to be the one that stays": (
        "لا يمكن إزالة ملف هناك على أي حال، فلا بد أن يكون هو الباقي"
    ),
    "the other files are parts of the longest video": "الملفات الأخرى أجزاء من أطول فيديو",
    "These files hold the same data, so only their place, name and date can tell them apart.": (
        "هذه الملفات تحمل البيانات نفسها، فلا يفرق بينها إلا المكان والاسم والتاريخ."
    ),
    "The rules only say which shot looks best: nothing in a burst is ever marked for removal "
    "by itself.": (
        "تحدد القواعد أي لقطة تبدو الأفضل فقط: لا يُعلَّم شيء من اللقطات المتتابعة للإزالة من "
        "تلقاء نفسه."
    ),
    "The full video is always kept and every clip is left for you to decide, so no rule can "
    "change anything here.": (
        "يُبقى دائمًا على الفيديو الكامل ويُترك كل مقطع مقتطع لقرارك، فلا تغير أي قاعدة شيئًا هنا."
    ),
    "Only the tags of these files are alike: every one is left for you to decide, so no rule "
    "can change anything here.": (
        "لا تتشابه في هذه الملفات إلا وسومها: يُترك كل منها لقرارك، فلا تغير أي قاعدة شيئًا هنا."
    ),
    # --- the rules: sentences and what turning one off can cost (titles: ar_reasons) ---
    "A file in a read-only folder is kept first.": (
        "يُبقى أولًا على الملف الذي في مجلد للقراءة فقط."
    ),
    "A file in a folder of copies, such as a chat app's or {downloads}, is given up first.": (
        "يُستغنى أولًا عن الملف الذي في مجلد نسخ، كمجلد تطبيق محادثة أو {downloads}."
    ),
    "A file in a folder where originals live, such as {camera} or {pictures}, is kept first.": (
        "يُبقى أولًا على الملف الذي في مجلد للأصول، مثل {camera} أو {pictures}."
    ),
    "A file in the library folder with the higher rank is kept first.": (
        "يُبقى أولًا على الملف الذي في مجلد المكتبة الأعلى رتبة."
    ),
    "A file that has other names (hard links) is kept first: removing one frees nothing.": (
        "يُبقى أولًا على الملف الذي له أسماء أخرى (روابط صلبة): إزالة أحدها لا تحرر مساحة."
    ),
    "A name given by a camera, a recorder or an app comes before one that marks a copy.": (
        "الاسم الذي تعطيه كاميرا أو مسجل أو تطبيق يسبق الاسم الذي يدل على نسخة."
    ),
    "The file taken first, or else changed first, is kept.": (
        "يُبقى على الملف الملتقط أولًا، وإلا فالمعدَّل أولًا."
    ),
    "A file near the top of its folder is kept before a buried one.": (
        "الملف القريب من أعلى مجلده يُبقى عليه قبل الملف المدفون في مجلدات فرعية."
    ),
    "A picture that is clearly better in one thing and worse in nothing is kept, wherever it "
    "lies.": ("يُبقى على الصورة الأفضل بوضوح في أمر وغير الأسوأ في أي أمر، أينما كانت."),
    "A good folder, name and date together can then win over the better picture.": (
        "قد يغلب حينئذ مجلد جيد واسم وتاريخ معًا الصورةَ الأفضل."
    ),
    "The picture with more pixels is kept.": "يُبقى على الصورة الأكثر بكسلات.",
    "The less compressed {format} is kept.": "يُبقى على ملف {format} الأقل ضغطًا.",
    "The sharper picture is kept.": "يُبقى على الصورة الأكثر حدة.",
    "The picture that still has its date, camera and place is kept.": (
        "يُبقى على الصورة التي لا تزال تحمل تاريخها وكاميرتها ومكانها."
    ),
    "The {format} that stores more for each pixel is kept.": (
        "يُبقى على ملف {format} الذي يخزن أكثر لكل بكسل."
    ),
    "The picture with fewer burnt-out and pitch-black parts is kept.": (
        "يُبقى على الصورة الأقل أجزاءً محترقة البياض أو حالكة السواد."
    ),
    "Camera raw, {formats} come before {others}.": (
        "ملفات الكاميرا الخام وصيغ {formats} تسبق {others}."
    ),
    "A video with its sound comes before a silent copy.": (
        "الفيديو الذي فيه صوته يسبق النسخة الصامتة."
    ),
    "A silent copy can then be kept; one with sound is still left for you to decide.": (
        "قد يُبقى حينئذ على نسخة صامتة، وتظل النسخة ذات الصوت متروكة لقرارك."
    ),
    "The larger picture is kept, unless it was only blown up from a smaller one.": (
        "يُبقى على الصورة الأكبر، ما لم تكن مجرد تكبير لصورة أصغر."
    ),
    "A copy scaled down for sharing can then be kept instead of the full-size original.": (
        "قد يُبقى حينئذ على نسخة مصغرة للمشاركة بدل الأصل بحجمه الكامل."
    ),
    "A video with twice the pictures a second is kept.": (
        "يُبقى على الفيديو الذي فيه ضعف عدد الصور في الثانية."
    ),
    "A copy that lost half of its motion can then be kept.": (
        "قد يُبقى حينئذ على نسخة فقدت نصف حركتها."
    ),
    "A video with {hdr} or 10-bit colour comes before a copy made for older screens.": (
        "الفيديو بألوان {hdr} أو 10 بت يسبق النسخة المصنوعة للشاشات الأقدم."
    ),
    "A copy that lost its {hdr} colour, which cannot be brought back, can then be kept.": (
        "قد يُبقى حينئذ على نسخة فقدت ألوان {hdr} التي لا يمكن استرجاعها."
    ),
    "The video with clearly more bits a second is kept, made comparable across codecs.": (
        "يُبقى على الفيديو ذي معدل البت الأعلى بوضوح، بعد جعل صيغ الترميز قابلة للمقارنة."
    ),
    "A copy squeezed hard by a chat app can then be kept instead of the original.": (
        "قد يُبقى حينئذ على نسخة ضغطها تطبيق محادثة ضغطًا شديدًا بدل الأصل."
    ),
    "The video that still has its camera, place and date is kept.": (
        "يُبقى على الفيديو الذي لا يزال يحمل كاميرته ومكانه وتاريخه."
    ),
    "The copy that is kept may then no longer say when and where it was taken.": (
        "قد لا تذكر النسخة المُبقى عليها حينئذ متى وأين صُوِّرت."
    ),
    "A video that is longer by half a second or more is kept.": (
        "يُبقى على الفيديو الأطول بنصف ثانية أو أكثر."
    ),
    "A copy with a piece cut off, up to a second, can then be kept.": (
        "قد يُبقى حينئذ على نسخة قُطع منها جزء لا يزيد على ثانية."
    ),
    "When quality is otherwise equal, the larger picture is kept.": (
        "عند تساوي الجودة فيما عدا ذلك يُبقى على الصورة الأكبر."
    ),
    "Which of two such files is kept is then left to folders, names and dates.": (
        "يُترك حينئذ اختيار أحد الملفين المتقاربين للمجلدات والأسماء والتواريخ."
    ),
    "When quality is otherwise equal, the higher bit rate is kept.": (
        "عند تساوي الجودة فيما عدا ذلك يُبقى على معدل البت الأعلى."
    ),
    "The longer video is kept, to a tenth of a second.": (
        "يُبقى على الفيديو الأطول، بدقة عُشر ثانية."
    ),
    "A lossless file ({formats}) comes before a compressed one.": (
        "الملف بلا فقد ({formats}) يسبق الملف المضغوط."
    ),
    "An {format} can then be kept instead of the lossless original.": (
        "قد يُبقى حينئذ على ملف {format} بدل الأصل بلا فقد."
    ),
    "The copy that kept more of the sound is kept: its bit rate, made comparable across "
    "codecs, and what is heard in it.": (
        "يُبقى على النسخة التي احتفظت بقدر أكبر من الصوت: بمعدل البت بعد جعل صيغ الترميز قابلة "
        "للمقارنة، وبما يُسمع فيها."
    ),
    "A copy with a poorer sound can then be kept.": "قد يُبقى حينئذ على نسخة صوتها أضعف.",
    "The copy with more usable tags and a cover is kept.": (
        "يُبقى على النسخة ذات الوسوم المفيدة الأكثر والغلاف."
    ),
    "A copy that no longer says what it is can then be kept.": (
        "قد يُبقى حينئذ على نسخة لم تعد تذكر ما هي."
    ),
    # --- the Phone page ---
    "Phone": "الهاتف",
    "Look through the groups and decide what to keep from your phone's browser. The phone can "
    "only look and decide: files are moved on this PC alone, with Apply.": (
        "تصفّح المجموعات وقرّر ما تُبقيه من متصفّح هاتفك. لا يملك الهاتف سوى العرض واتخاذ "
        "القرارات: الملفات لا تُنقل إلا من هذا الكمبيوتر بتنفيذ القرارات."
    ),
    "Use it on your home Wi-Fi or on this PC's own hotspot, not on a public network: the "
    "connection is not encrypted.": (
        "استخدمها على شبكة الواي فاي المنزلية أو على نقطة اتصال هذا الكمبيوتر، لا على شبكة عامة: "
        "فالاتصال غير مشفَّر."
    ),
    "Windows may ask once whether to allow it: allow it in private networks only.": (
        "قد يسألك نظام ويندوز مرة واحدة هل تسمح به: اسمح به في الشبكات الخاصة فقط."
    ),
    "This PC is not in a local network. Connect it to one, or turn on its hotspot.": (
        "هذا الكمبيوتر ليس في شبكة محلية. صِله بواحدة، أو شغّل نقطة الاتصال فيه."
    ),
    "Network:": "الشبكة:",
    "This PC's own hotspot": "نقطة اتصال هذا الكمبيوتر",
    "{name} (virtual adapter)": "{name} (محوّل افتراضي)",
    "Turn on": "تشغيل",
    "Turn off": "إيقاف التشغيل",
    "Point the phone's camera at the code, or open this address on the phone:": (
        "وجّه كاميرا الهاتف إلى الرمز، أو افتح هذا العنوان على الهاتف:"
    ),
    "and type this code:": "واكتب هذا الرمز:",
    "The code is good for {time} more.": "يبقى الرمز صالحًا لمدة {time}.",
    "New code": "رمز جديد",
    "Connect another phone": "توصيل هاتف آخر",
    "The code was given up after too many wrong tries.": ("أُلغي الرمز بعد محاولات خاطئة كثيرة."),
    "A phone is connected. The code worked once and is gone.": (
        "هاتف متصل. عمل الرمز مرة واحدة وانتهى."
    ),
    "The code has run out.": "انتهت صلاحية الرمز.",
    "Connected phones:": "الهواتف المتصلة:",
    "No phone yet.": "لا يوجد هاتف بعد.",
    "{name} at {address}, connected {time}": "{name} على {address}، متصل منذ {time}",
    "Disconnect": "قطع الاتصال",
    "Saving a decision from the phone": "حفظ قرار من الهاتف",
    "The phone changed a decision, so the preview was closed. Open it again to see what would "
    "move.": ("غيّر الهاتف قرارًا، فأُغلقت المعاينة. افتحها من جديد لترى ما سيُنقل."),
    "The phone page turned itself off: no phone used it for an hour.": (
        "أوقفت صفحة الهاتف نفسها: لم يستخدمها أي هاتف منذ ساعة."
    ),
    "The phone page stopped working and was turned off.": (
        "توقفت صفحة الهاتف عن العمل فأُوقف تشغيلها."
    ),
    "The phone page cannot be turned on: {reason}": "تعذّر تشغيل صفحة الهاتف: {reason}",
    "The decisions of this group have changed since, perhaps on a phone. Nothing was changed.": (
        "تغيّرت قرارات هذه المجموعة منذ ذلك الحين، ربما من هاتف. لم يتغيّر شيء."
    ),
    "The network changed. Check which one, then turn on again.": (
        "تغيّرت الشبكة. تحقّق من الشبكة المختارة ثم شغّلها من جديد."
    ),
    # the About box
    "About": "حول",
    "About MediaSift": "حول MediaSift",
    "Version {version}": "الإصدار {version}",
    "{licence} licence, Copyright {name}": "رخصة {licence}، حقوق النشر محفوظة لـ {name}",
    "Nothing is deleted directly, and everything stays on this computer.": (
        "لا يُحذف شيء مباشرةً، ويبقى كل شيء على هذا الكمبيوتر."
    ),
    "MediaSift uses {qt} and {pyside} under the {licence} version 3, and other free software.": (
        "يستخدم MediaSift مكتبتي {qt} و{pyside} بموجب رخصة {licence} الإصدار 3، وبرمجيات حرة أخرى."
    ),
    "Licences and notices": "التراخيص والإشعارات",
    "The notices file is missing: {path}": "ملف الإشعارات غير موجود: {path}",
    "MediaSift was installed as a {python} package. Its parts are separate packages, each "
    "with its own licence, which the package holds. The main ones are:": (
        "ثُبِّت MediaSift كحزمة {python}. أجزاؤه حزم منفصلة، لكل منها رخصتها المرفقة بالحزمة. وأهمها:"
    ),
    # what the library says when something goes wrong
    "A file changed while it was being used: {detail}": "تغيّر ملف أثناء استخدامه: {detail}",
    "A file could not be moved or read: {detail}": "تعذّر نقل ملف أو قراءته: {detail}",
    "A folder name is empty (//).": "أحد أسماء المجلدات فارغ (//).",
    "An earlier action was interrupted. Open the library again to finish it first.": (
        "انقطع إجراء سابق. افتح المكتبة من جديد لإكماله أولًا."
    ),
    "Another program is using the library {path}. Close it, then try again.": (
        "يستخدم برنامج آخر المكتبة {path}. أغلقه ثم أعد المحاولة."
    ),
    "Another program is using the library. Close it, then try again.": (
        "يستخدم برنامج آخر المكتبة. أغلقه ثم أعد المحاولة."
    ),
    "Another program is using the library: {detail}": "يستخدم برنامج آخر المكتبة: {detail}",
    "Left as it was, to be safe: {detail}": "تُرك كما هو حرصًا على السلامة: {detail}",
    "No connection can be opened on {address}: {detail}": (
        "تعذّر فتح اتصال على {address}: {detail}"
    ),
    "Not found: {path}": "غير موجود: {path}",
    "The brace {brace} at position {position} has no partner.": (
        "القوس {brace} في الموضع {position} ليس له مقابل."
    ),
    "The database in the library folder is not a MediaSift library.": (
        "قاعدة البيانات في مجلد المكتبة ليست مكتبة MediaSift."
    ),
    "The disk is full. Free some space and try again.": (
        "القرص ممتلئ. أفرغ بعض المساحة ثم أعد المحاولة."
    ),
    "The file name must end with {ext}, so that files keep their extension.": (
        "يجب أن ينتهي اسم الملف بـ {ext} لتحتفظ الملفات بامتدادها."
    ),
    "The folder {path} is turned off.": "المجلد {path} معطَّل.",
    "The library cannot be kept in this folder. Use a folder on a disk of this computer.": (
        "لا يمكن حفظ المكتبة في هذا المجلد. استخدم مجلدًا على قرص في هذا الكمبيوتر."
    ),
    "The library cannot be read: {reason}": "تعذّرت قراءة المكتبة: {reason}",
    "The library cannot be used: {detail}": "لا يمكن استخدام المكتبة: {detail}",
    "The library could not be copied first, so it was not upgraded: {detail}": (
        "تعذّر نسخ المكتبة أولًا، فلم تتم ترقيتها: {detail}"
    ),
    "The library folder {path} cannot be made: {detail}": (
        "تعذّر إنشاء مجلد المكتبة {path}: {detail}"
    ),
    "The library was made by a newer version of MediaSift. Please update MediaSift.": (
        "أُنشئت المكتبة بإصدار أحدث من MediaSift. يُرجى تحديث MediaSift."
    ),
    "The library was made by an older version of MediaSift. Scan to upgrade it.": (
        "أُنشئت المكتبة بإصدار أقدم من MediaSift. شغّل الفحص لترقيتها."
    ),
    "The library's database is damaged.": "قاعدة بيانات المكتبة تالفة.",
    "The name template is empty.": "قالب الأسماء فارغ.",
    "The report cannot be written: {detail}": "تعذّرت كتابة التقرير: {detail}",
    "The settings cannot be used: {detail}": "لا يمكن استخدام الإعدادات: {detail}",
    "The settings file {path} cannot be read: {detail}": (
        "تعذّرت قراءة ملف الإعدادات {path}: {detail}"
    ),
    "The settings file {path} cannot be used: {reason}": (
        "لا يمكن استخدام ملف الإعدادات {path}: {reason}"
    ),
    "The system refused access: {path}": "رفض النظام الوصول: {path}",
    "The template must not start or end with a slash.": (
        "يجب ألا يبدأ القالب أو ينتهي بشرطة مائلة."
    ),
    "There is no library in {path}.": "لا توجد مكتبة في {path}.",
    "This disk is read-only: {path}": "هذا القرص للقراءة فقط: {path}",
    "This session has nothing left to undo.": "لم يبقَ في هذه الجلسة ما يمكن التراجع عنه.",
    "Unknown field {field} at position {position}. The fields are: {all}.": (
        "حقل غير معروف {field} في الموضع {position}. الحقول هي: {all}."
    ),
    "unknown setting: {key}": "إعداد غير معروف: {key}",
    "{address} is not an address of a private network.": "{address} ليس عنوانًا في شبكة خاصة.",
    "{key}: a list of texts is needed": "{key}: المطلوب قائمة نصوص",
    "{key}: a whole number is needed": "{key}: المطلوب عدد صحيح",
    "{key}: must be from {low} to {high}, not {value}": (
        "{key}: يجب أن تكون القيمة من {low} إلى {high}، لا {value}"
    ),
    "{key}: must be one of {choices}": "{key}: يجب أن تكون إحدى القيم {choices}",
    "{key}: {on} or {off} is needed": "{key}: المطلوب {on} أو {off}",
    "{key}: the path of a program is needed, or nothing to find it by itself": (
        "{key}: المطلوب مسار برنامج، أو لا شيء ليُبحث عنه تلقائيًا"
    ),
    "{name} was not found": "لم يُعثر على {name}",
    "{name} was not found at {path} (the {setting} setting)": (
        "لم يُعثر على {name} في {path} (الإعداد {setting})"
    ),
    "{path} already exists. MediaSift never overwrites a file.": (
        "{path} موجود بالفعل. لا يستبدل MediaSift أي ملف."
    ),
    "{path} cannot be made: {detail}": "تعذّر إنشاء {path}: {detail}",
    "{path} cannot be read: {detail}": "تعذّرت قراءة {path}: {detail}",
    "{path} cannot be used: {detail}": "لا يمكن استخدام {path}: {detail}",
    "{path} does not exist.": "{path} غير موجود.",
    "{path} has changed. Scan again, then try once more.": (
        "تغيّر {path}. أعد الفحص ثم حاول مرة أخرى."
    ),
    "{path} is a link, which MediaSift does not follow.": "{path} رابط، ولا يتبعه MediaSift.",
    "{path} is already in the library.": "{path} موجود في المكتبة بالفعل.",
    "{path} is in a quarantine folder.": "{path} داخل مجلد العزل.",
    "{path} is not a folder.": "{path} ليس مجلدًا.",
    "{path} is not in a folder of the library. Add it, or a folder that holds it, first.": (
        "{path} ليس داخل أحد مجلدات المكتبة. أضفه، أو أضف مجلدًا يحتويه، أولًا."
    ),
    "{path} is reached through a link. Use its real path.": (
        "الوصول إلى {path} يمر عبر رابط. استخدم مساره الحقيقي."
    ),
    "{path} is read-only.": "{path} للقراءة فقط.",
    "{path} overlaps {other}, which is already in the library.": (
        "{path} متداخل مع {other} الموجود في المكتبة بالفعل."
    ),
}
