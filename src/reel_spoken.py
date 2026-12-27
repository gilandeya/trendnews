"""أسلوب الراوي ونسخة القراءة والسياق الصوتي للمشاهد المتجاورة."""
import re
from html import escape

from .meta_original import _fold


STYLE = (
    "اكتب للأذن. من الهوك إلى سؤال الختام، بما فيه أسئلة التحليل والوصلات وكل البدائل، "
    "تخيّل أنك تحكي الخبر لشخص واحد أمامك بفصحى يومية سهلة. اجعل السامع يفهم من أول مرة بلا شاشة. "
    "ابدأ بتفصيل يثير فضوله. سمّ الفاعل واستخدم فعلًا مباشرًا. فكرة واحدة في النَّفَس ونوّع طول الجمل. "
    "اسأل كما تسأل صديقًا عن شيء محدد، لا كمن يمتحنه أو يدير مقابلة. "
    "مثال للأسلوب فقط عند ثبوت المعنى، بدل «ما مدى حاجة المدينة إلى استقدام المزيد من الأطباء؟» "
    "قل «هل تحتاج المدينة إلى أطباء أكثر؟». لا تنقل المثال إلى الخبر. "
    "التقط تفصيلًا مما سمعناه لتمهّد لما سيأتي. تجنّب لازمة متكررة أو مقدمة مثل «وهنا يطرح السؤال نفسه». "
    "اقرأ كلام الراوي متصلًا في ذهنك واحذف ما تتعثر به، بلا نقاط تعليق أو تعليمات أداء. "
    "حافظ على الإسناد والاحتمال والنفي والأرقام. لا تخترع رأيًا شخصيًا أو تجربة للراوي ولا تغيّر أقوال الضيوف. "
    "جرّب الختام مع «برأيك» عند القراءة فقط، ولا تكتبها."
)

_FILLER = re.compile(r"\b(?:و?هنا يطرح السؤال نفسه|و?في خضم هذه التطورات|"
                     r"و?يبقي السؤال المطروح|و?مما لا شك فيه|و?من الجدير بالذكر|"
                     r"و?في ظل هذه المعطيات|و?في هذا السياق تحديدا)\b")


def friction(script):
    """ترجيح بين نصوص اجتازت الفحص. لا نوقف الإنتاج أو نحذف من النص آليًا."""
    from . import reel_script, tts
    count = 0
    for scene in script["scenes"]:
        if scene.get("kind") not in reel_script.SPOKEN_KINDS or scene.get("role") == "quote":
            continue
        text = scene.get("text") or ""
        count += len(_FILLER.findall(_fold(text))) + len(re.findall(r"…|\.{2,}|[!?؟]{2,}", text))
        for sentence in tts.split_sentences(text):
            count += int(sentence.count("،") >= 3)
    return count


def closing_question_text(q, cfg):
    from . import reel_council
    text = reel_council.clean_closing(str(q or ""))
    words = cfg.path("reel.closing.question_words", []) or []
    from . import tts
    if text.startswith("و") and tts.strip_tashkeel(text[1:]).split(" ", 1)[0].rstrip("؟?،,.!") in words:
        return re.sub(r"^و[ً-ْٰ]*", "", text)
    return text


def closing_label(cfg, question):
    label = str(cfg.path("reel.texts.closing_label") or "").strip(" .…")
    if label == "برأيك" and re.search("[ً-ْٰ]", question):
        return "بِرَأْيِكَ"
    return label


def line(script, scene, cfg):
    kind = scene.get("kind")
    text = (scene.get("text") or "").strip()
    if kind == "title_card":
        return script.get("title") or text
    if kind == "question":
        label = closing_label(cfg, text)
        return (label + "، " if label else "") + closing_question_text(text, cfg)
    return text if kind == "narration" else ""


def neighbours(script, order, cfg):
    """سياق نصي فقط بترتيب العرض، لا نعبر مداخلة ضيف أو اقتباسًا."""
    from . import tts
    result = {}
    previous = None
    for i, scene in order:
        sentences = tts.split_sentences(line(script, scene, cfg))
        if not sentences or scene.get("role") == "quote":
            previous = None
            continue
        tag = f"s{i:02d}"
        result[tag] = ("", "")
        if previous:
            last, tail = previous
            result[last] = (result[last][0], sentences[0])
            result[tag] = (tail, "")
        previous = tag, sentences[-1]
    return result


def reading_lines(draft, cfg):
    if not draft.get("editorial_date"):
        return []
    script = draft["script"]
    rows = []
    for scene in script["scenes"]:
        if scene.get("kind") in ("clip", "cold_open_clip"):
            rows.extend(["*— مقطع من المصدر —*", ""])
        elif text := line(script, scene, cfg):
            rows.extend(["> " + escape(" ".join(text.split())), ""])
    return ["<details>", "<summary>🎙️ نص الراوي للقراءة بصوتك</summary>", "",
            *rows, "</details>", ""]
